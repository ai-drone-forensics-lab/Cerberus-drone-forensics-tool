"""Match registered entries to a replay of their original source."""

from collections import Counter
from uuid import UUID


type EntryIdentity = tuple[bytes | UUID | None, str, str, int | None, int | None]


def image_child_index(metadata: object) -> int | None:
    index = metadata.get("child_index") if isinstance(metadata, dict) else None
    return index if type(index) is int and index >= 0 else None


class EntryIndex[T]:
    def __init__(self) -> None:
        self._entries: dict[EntryIdentity, T | None] = {}
        self._path_counts: Counter[tuple] = Counter()

    def add(self, identity: EntryIdentity, entry: T) -> None:
        self._path_counts[identity[:-1]] += 1
        self._entries[identity] = None if identity in self._entries else entry

    def match(self, identity: EntryIdentity, *, consume: bool = False) -> T | None:
        if identity not in self._entries and identity[-1] is not None and self._path_counts[identity[:-1]] == 1:
            # An older row can omit the image ordinal only if its original path is unique.
            identity = (*identity[:-1], None)
        entry = self._entries.get(identity)
        if entry is not None and consume:
            del self._entries[identity]
        return entry

    def __bool__(self) -> bool:
        return bool(self._entries)
