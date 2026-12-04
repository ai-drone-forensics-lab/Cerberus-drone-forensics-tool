"""Parse a local, file-and-feature-scoped key/initial-IV text file."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


_FILE = re.compile(r"FlightRecord_[^\\/]+\.txt", re.IGNORECASE)
_GROUP = re.compile(r"\[([A-Z][A-Z0-9_]*)\]")
_KEY = re.compile(r"Key \(hex\):\s*([0-9a-fA-F]{64})", re.IGNORECASE)
_IV = re.compile(r"Initial IV \(hex\):\s*([0-9a-fA-F]{32})", re.IGNORECASE)
_HASH = re.compile(r"(?:Source )?SHA-256:\s*([0-9a-fA-F]{64})", re.IGNORECASE)
_MISSING_NOTE = re.compile(r"[A-Z][A-Z0-9_]*:\s*NO KEY\s*\(\d+ records?\)", re.IGNORECASE)
MAX_KEY_FILE_BYTES = 1024 * 1024


class KeyInputError(ValueError):
    """Malformed or incomplete local key metadata; never contains key bytes."""


@dataclass(frozen=True, slots=True)
class KeyPair:
    key: bytes = field(repr=False)
    initial_iv: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if len(self.key) != 32 or len(self.initial_iv) != 16:
            raise KeyInputError("expected a 32-byte AES key and 16-byte initial IV")


@dataclass(frozen=True, slots=True)
class FileKeys:
    source_name: str
    groups: dict[str, KeyPair] = field(repr=False)
    source_sha256: str | None = None


def read_key_file(path: Path) -> dict[str, FileKeys]:
    """Read the existing human-readable key/IV notes without persisting values."""
    path = Path(path)
    if not path.is_file() or path.stat().st_size > MAX_KEY_FILE_BYTES:
        raise KeyInputError("key input is missing or exceeds the size limit")
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    result: dict[str, FileKeys] = {}
    name: str | None = None
    group: str | None = None
    groups: dict[str, KeyPair] = {}
    key: bytes | None = None
    iv: bytes | None = None
    source_hash: str | None = None
    missing_notes = False
    footer_note = False

    def finish_group() -> None:
        nonlocal key, iv
        if group is None:
            return
        if key is None or iv is None:
            raise KeyInputError(f"incomplete key/IV for {name}, group {group}")
        if group in groups:
            raise KeyInputError(f"duplicate group {group} for {name}")
        groups[group] = KeyPair(key, iv)
        key = iv = None

    def finish_file() -> None:
        if name is None:
            return
        finish_group()
        if not groups:
            raise KeyInputError(f"no feature groups for {name}")
        if name in result:
            raise KeyInputError(f"duplicate FlightRecord entry: {name}")
        result[name] = FileKeys(name, dict(groups), source_hash)

    for line_number, original in enumerate(lines, 1):
        line = original.strip()
        if not line or set(line) == {"="}:
            continue
        if _FILE.fullmatch(line):
            finish_file()
            name, group, groups, key, iv, source_hash = line, None, {}, None, None, None
            missing_notes = False
            footer_note = False
            continue
        if name is None:
            # Existing notes have a descriptive preamble before the first file.
            continue
        if line.startswith('참고:'):
            footer_note = True
            continue
        if line in {"[키 미확보 그룹]", "[MISSING GROUPS]"}:
            finish_group()
            group, key, iv = None, None, None
            missing_notes = True
            continue
        if missing_notes and _MISSING_NOTE.fullmatch(line):
            # Descriptive absence notes are not key material. Strict key
            # coverage validation still runs during conversion as before.
            continue
        match = _GROUP.fullmatch(line)
        if match:
            finish_group()
            group = match.group(1)
            missing_notes = False
            footer_note = False
            continue
        match = _HASH.fullmatch(line)
        if match and group is None:
            source_hash = match.group(1).lower()
            continue
        if line.lower().startswith("key (hex):"):
            match = _KEY.fullmatch(line)
            if group is None or match is None or key is not None:
                raise KeyInputError(f"invalid key entry at line {line_number}")
            key = bytes.fromhex(match.group(1))
            continue
        if line.lower().startswith("initial iv (hex):"):
            match = _IV.fullmatch(line)
            if group is None or match is None or iv is not None:
                raise KeyInputError(f"invalid IV entry at line {line_number}")
            iv = bytes.fromhex(match.group(1))
            continue
        if footer_note:
            continue
        raise KeyInputError(f"unrecognized key file structure at line {line_number}")
    finish_file()
    if not result:
        raise KeyInputError("key input contains no FlightRecord entries")
    return result
