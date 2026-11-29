"""Step 3: identifiers the records carry.

The identifiers are the ones the COMMON DB has a column for, the same for every aircraft: aircraft.serial_number
(aircraft), app_info.account_email (account), app_info.app_id (app) and device.model (device).
The original text stays in the COMMON DB. The analysis DB gets its SHA-256, which tells whether two sources
name the same account, aircraft or device, and a form for display: an account and a serial number are masked, a
device model and an app identifier are shown as they are.
"""

import hashlib
from dataclasses import dataclass

RULE_VERSION = "0.2.0"
MASKED_KINDS = ("account", "aircraft")


@dataclass(frozen=True, slots=True)
class Identity:
    record_id: int
    id_kind: str
    id_hash: str
    id_masked: str


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _middle(value: str) -> str:
    if len(value) <= 6:
        return value[:1] + "*" * (len(value) - 1)
    return value[:4] + "*" * (len(value) - 6) + value[-2:]


def mask(kind: str, value: str) -> str:
    if kind not in MASKED_KINDS:
        return value
    if kind == "account" and "@" in value:
        local, _, domain = value.rpartition("@")
        return local[:1] + "*" * max(len(local) - 1, 1) + "@" + domain
    return _middle(value)


def identities(values: list[tuple[int, str, str]]) -> list[Identity]:
    """One row per record, kind and value from (record_id, id_kind, value)."""
    seen: set[tuple[int, str, str]] = set()
    rows = []
    for record_id, kind, value in values:
        if not value:
            continue
        key = (record_id, kind, digest(value))
        if key not in seen:
            seen.add(key)
            rows.append(Identity(record_id, kind, key[2], mask(kind, value)))
    return rows
