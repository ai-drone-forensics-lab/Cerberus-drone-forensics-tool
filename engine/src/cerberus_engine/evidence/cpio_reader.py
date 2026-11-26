"""Read bounded newc CPIO records without extracting filesystem links."""

import io
import os
import re
import stat
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import BinaryIO

from .limits import MAX_ARCHIVE_METADATA_BYTES, ResourceLimitError, check_entry_limit


_NEWC_MAGIC = b"070701"
_NEWC_HEADER_SIZE = 110
_BINARY_HEADER_SIZE = 26
_MAX_NAME_BYTES = 65536
_HEX_FIELDS = re.compile(b"[0-9A-Fa-f]{104}")
_MEMBER_KINDS = {stat.S_IFREG: "file", stat.S_IFDIR: "directory", stat.S_IFLNK: "symlink"}
_BINARY_MODE_TYPES = {
    0, stat.S_IFREG, stat.S_IFDIR, stat.S_IFLNK, stat.S_IFIFO, stat.S_IFSOCK, stat.S_IFCHR, stat.S_IFBLK,
}


class CpioFormatError(ValueError):
    """The CPIO record structure cannot be verified."""


@dataclass(frozen=True, slots=True)
class CpioMember:
    index: int
    name: str
    kind: str
    size: int
    mode: int
    mtime: int
    link_target: str | None
    header_offset: int
    data_offset: int
    uid: int
    gid: int
    inode: int
    device_major: int
    device_minor: int
    rdevice_major: int
    rdevice_minor: int
    nlink: int
    _source_version: tuple[int, ...] = field(repr=False, compare=False)
    link_target_index: int | None = None


def cpio_identification(prefix: bytes) -> str | None:
    """Identify supported newc and known unsupported CPIO variants."""
    if prefix.startswith(_NEWC_MAGIC):
        return "newc"
    if prefix.startswith(b"070702"):
        return "crc"
    if prefix.startswith(b"070707"):
        return "odc"
    magic = prefix[:2]
    if len(prefix) >= _BINARY_HEADER_SIZE and magic in {b"\x71\xc7", b"\xc7\x71"}:
        byte_order = "big" if magic == b"\x71\xc7" else "little"
        mode = int.from_bytes(prefix[6:8], byte_order)
        namesize = int.from_bytes(prefix[20:22], byte_order)
        if stat.S_IFMT(mode) in _BINARY_MODE_TYPES and namesize > 1:
            return "binary"
    return None


def _source_version(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _aligned_offset(offset: int) -> int:
    return (offset + 3) & ~3


def scan_cpio(path: Path) -> tuple[CpioMember, ...]:
    """Validate the complete member table before any payload is staged."""
    members: list[CpioMember] = []
    metadata_bytes = 0
    with path.open("rb") as source:
        information = os.fstat(source.fileno())
        version = _source_version(information)
        source_size = information.st_size
        variant = cpio_identification(source.read(_BINARY_HEADER_SIZE))
        if variant is None:
            raise CpioFormatError("CPIO magic is missing or invalid.")
        if variant != "newc":
            raise NotImplementedError(f"CPIO {variant} format is unsupported.")
        source.seek(0)

        def read_metadata(size: int) -> bytes:
            nonlocal metadata_bytes
            metadata_bytes += size
            if metadata_bytes > MAX_ARCHIVE_METADATA_BYTES:
                raise ResourceLimitError("INPUT_LIMIT_EXCEEDED", "CPIO metadata exceeds the read limit.")
            data = source.read(size)
            if len(data) != size:
                raise CpioFormatError("CPIO metadata is truncated.")
            return data

        def read_padding(size: int) -> None:
            if any(read_metadata(size)):
                raise CpioFormatError("CPIO padding contains nonzero data.")

        while True:
            header_offset = source.tell()
            if header_offset == source_size:
                raise CpioFormatError("CPIO archive is missing its trailer.")
            header = read_metadata(_NEWC_HEADER_SIZE)
            if header[:6] != _NEWC_MAGIC or _HEX_FIELDS.fullmatch(header[6:]) is None:
                raise CpioFormatError(f"Invalid newc header at byte {header_offset}.")
            inode, mode, uid, gid, nlink, mtime, size, dev_major, dev_minor, rdev_major, rdev_minor, namesize, checksum = (
                int(header[index:index + 8], 16) for index in range(6, _NEWC_HEADER_SIZE, 8)
            )
            if checksum != 0 or namesize < 2:
                raise CpioFormatError(f"Invalid newc checksum field or name length at byte {header_offset}.")
            if namesize > _MAX_NAME_BYTES:
                raise ResourceLimitError("INPUT_LIMIT_EXCEEDED", "CPIO member name exceeds the read limit.")
            raw_name = read_metadata(namesize)
            name_data = raw_name.rstrip(b"\0")
            if not raw_name.endswith(b"\0") or not name_data or b"\0" in name_data:
                raise CpioFormatError(f"Invalid CPIO member name at byte {header_offset}.")
            # CPIO stores byte strings without a declared encoding.
            name = name_data.decode("utf-8", errors="surrogateescape")
            read_padding(_aligned_offset(source.tell()) - source.tell())
            data_offset = source.tell()
            data_end = data_offset + size
            next_offset = _aligned_offset(data_end)
            if next_offset > source_size:
                raise CpioFormatError(f"Truncated CPIO member at byte {header_offset}.")
            if name == "TRAILER!!!":
                if size:
                    raise CpioFormatError("CPIO trailer has a nonempty payload.")
                while source.tell() < source_size:
                    read_padding(min(65536, source_size - source.tell()))
                break

            check_entry_limit(len(members) + 1)
            kind = _MEMBER_KINDS.get(stat.S_IFMT(mode), "other")
            link_target = None
            if kind == "symlink":
                if size > _MAX_NAME_BYTES:
                    raise ResourceLimitError("INPUT_LIMIT_EXCEEDED", "CPIO link target exceeds the read limit.")
                target = read_metadata(size)
                if not target or b"\0" in target:
                    raise CpioFormatError(f"Invalid CPIO symbolic link target at byte {header_offset}.")
                link_target = target.decode("utf-8", errors="surrogateescape")
            elif kind == "file":
                source.seek(data_end)
            elif size:
                raise CpioFormatError(f"Unexpected CPIO payload for a special entry at byte {header_offset}.")
            read_padding(next_offset - source.tell())
            members.append(CpioMember(
                index=len(members), name=name, kind=kind, size=size, mode=mode, mtime=mtime,
                link_target=link_target, header_offset=header_offset, data_offset=data_offset,
                uid=uid, gid=gid, inode=inode, device_major=dev_major, device_minor=dev_minor,
                rdevice_major=rdev_major, rdevice_minor=rdev_minor, nlink=nlink, _source_version=version,
            ))
        if _source_version(os.fstat(source.fileno())) != version:
            raise OSError("CPIO source changed while its member table was being read.")
    return _resolve_hardlinks(members)


def _resolve_hardlinks(members: list[CpioMember]) -> tuple[CpioMember, ...]:
    groups: dict[tuple[int, int, int], list[CpioMember]] = defaultdict(list)
    for member in members:
        if member.kind == "file" and member.nlink > 1:
            groups[member.device_major, member.device_minor, member.inode].append(member)
    for group in groups.values():
        if len(group) < 2:
            continue
        data_records = [member for member in group if member.size]
        if len(data_records) > 1:
            raise CpioFormatError("CPIO hard links have multiple payload records for one inode.")
        owner = data_records[0] if data_records else group[0]
        for member in group:
            if member != owner:
                members[member.index] = replace(
                    member, kind="hardlink", link_target=owner.name, link_target_index=owner.index,
                )
    return tuple(members)


class _MemberBody(io.RawIOBase):
    def __init__(self, source: BinaryIO, size: int):
        super().__init__()
        self.source = source
        self.remaining = size

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: bytearray) -> int:
        view = memoryview(buffer)[:self.remaining]
        if not view:
            return 0
        count = self.source.readinto(view)
        if not count:
            raise CpioFormatError("CPIO member body is truncated.")
        self.remaining -= count
        return count


@contextmanager
def open_cpio_member(path: Path, member: CpioMember) -> Iterator[BinaryIO]:
    """Stream only the recorded payload bytes of a regular member."""
    if member.kind != "file":
        raise ValueError("Only a regular CPIO member has a materializable payload.")
    with path.open("rb") as source:
        if _source_version(os.fstat(source.fileno())) != member._source_version:
            raise OSError("CPIO source changed after its member table was read.")
        source.seek(member.data_offset)
        with io.BufferedReader(_MemberBody(source, member.size)) as body:
            yield body
        if _source_version(os.fstat(source.fileno())) != member._source_version:
            raise OSError("CPIO source changed while a member was being read.")
