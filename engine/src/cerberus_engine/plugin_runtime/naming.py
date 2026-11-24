"""Validate plugin identifier syntax without maintaining a value registry."""

import re


_PROFILE_ID = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){3,}")
_REVISION = re.compile(r"[1-9][0-9]*")
_RECORD_KIND = re.compile(r"[a-z]+(?:_[a-z]+)*")
_PLATFORMS = frozenset({"aircraft", "android", "ios"})


def valid_profile_id(value):
    """Accept manufacturer.model.platform.data identifiers from section 5.5."""
    return (isinstance(value, str) and _PROFILE_ID.fullmatch(value) is not None
            and value.split(".")[2] in _PLATFORMS)


def valid_profile_revision(value):
    """Accept positive ASCII decimal strings without numeric conversion."""
    return isinstance(value, str) and _REVISION.fullmatch(value) is not None


def valid_record_kind(value):
    """Accept lowercase English words separated by single underscores."""
    return isinstance(value, str) and _RECORD_KIND.fullmatch(value) is not None
