"""Read FAT slots in directory order."""

from dataclasses import dataclass, field
from typing import BinaryIO


SLOT_SIZE = 32
_MAX_LONG_NAME_SLOTS = 20
_CLUSTER_MASKS = {12: 0xFFF, 16: 0xFFFF, 32: 0x0FFFFFFF}


def _uint(data: bytes, start: int, end: int) -> int:
    return int.from_bytes(data[start:end], "little")


def _fat_geometry(boot: bytes, fat_type: str) -> tuple[int, int, int, int] | None:
    if len(boot) != 512 or boot[510:] != b"\x55\xaa":
        return None
    sector = _uint(boot, 11, 13)
    reserved = _uint(boot, 14, 16)
    tables = boot[16]
    fat_sectors = _uint(boot, 36, 40) if fat_type == "fat32" else _uint(boot, 22, 24)
    if sector not in {512, 1024, 2048, 4096} or not (reserved and tables and fat_sectors):
        return None
    return sector, reserved, tables, fat_sectors


def tsk_entry_base(boot: bytes, fat_type: str) -> int | None:
    geometry = _fat_geometry(boot, fat_type)
    if geometry is None:
        return None
    sector, reserved, tables, fat_sectors = geometry
    return (reserved + tables * fat_sectors) * sector


@dataclass(frozen=True, slots=True)
class FatLayout:
    bits: int
    fat_offset: int
    fat_length: int
    root_offset: int
    root_length: int
    root_cluster: int | None
    data_offset: int
    cluster_size: int
    last_cluster: int

    @classmethod
    def from_boot(cls, boot: bytes, fat_type: str) -> "FatLayout | None":
        geometry = _fat_geometry(boot, fat_type)
        if geometry is None:
            return None
        sector, reserved, tables, fat_sectors = geometry
        sectors_per_cluster = boot[13]
        if sectors_per_cluster not in {1, 2, 4, 8, 16, 32, 64, 128}:
            return None
        bits = int(fat_type[3:])
        root_length = _uint(boot, 17, 19) * SLOT_SIZE if bits != 32 else 0
        root_sector = reserved + tables * fat_sectors
        data_sector = root_sector + (root_length + sector - 1) // sector
        total_sectors = _uint(boot, 19, 21) or _uint(boot, 32, 36)
        clusters = (total_sectors - data_sector) // sectors_per_cluster
        if clusters <= 0:
            return None
        active = 0
        root_cluster = None
        if bits == 32:
            flags = _uint(boot, 40, 42)
            active = flags & 0x0F if flags & 0x80 else 0
            root_cluster = _uint(boot, 44, 48) & _CLUSTER_MASKS[32]
        if active >= tables:
            return None
        last_cluster = min(clusters + 1, _CLUSTER_MASKS[bits] - 0x10)
        return cls(bits, (reserved + active * fat_sectors) * sector, fat_sectors * sector,
                   root_sector * sector, root_length, root_cluster, data_sector * sector,
                   sectors_per_cluster * sector, last_cluster)

    def cluster_offset(self, cluster: int) -> int:
        return self.data_offset + (cluster - 2) * self.cluster_size

    def cluster_at(self, offset: int) -> int | None:
        cluster = (offset - self.data_offset) // self.cluster_size + 2
        return cluster if 2 <= cluster <= self.last_cluster else None

    def first_cluster(self, entry: bytes) -> int:
        cluster = _uint(entry, 26, 28)
        if self.bits == 32:
            cluster |= (_uint(entry, 20, 22) & 0x0FFF) << 16
        return cluster

    def next_cluster(self, volume: BinaryIO, cluster: int) -> int | None:
        if self.bits == 12:
            index, size = cluster + cluster // 2, 2
        else:
            size = self.bits // 8
            index = cluster * size
        if index + size > self.fat_length:
            return None
        volume.seek(self.fat_offset + index)
        raw = volume.read(size)
        if len(raw) != size:
            return None
        value = int.from_bytes(raw, "little")
        if self.bits == 12 and cluster % 2:
            value >>= 4
        value &= _CLUSTER_MASKS[self.bits]
        return value if 2 <= value <= self.last_cluster else None


@dataclass(slots=True)
class FatDirectory:
    layout: FatLayout
    next_cluster: int | None
    fixed_root: bool = False
    _previous: dict[int, int | None] = field(default_factory=dict, init=False)
    _last: int | None = field(default=None, init=False)

    def _previous_slot(self, volume: BinaryIO, offset: int) -> int | None:
        layout = self.layout
        if self.fixed_root:
            if layout.root_offset < offset < layout.root_offset + layout.root_length:
                return offset - SLOT_SIZE
            return None
        cluster = layout.cluster_at(offset)
        if cluster is None:
            return None
        if offset > layout.cluster_offset(cluster):
            return offset - SLOT_SIZE
        while cluster not in self._previous and self.next_cluster is not None:
            current = self.next_cluster
            if current in self._previous or not 2 <= current <= layout.last_cluster:
                self.next_cluster = None
                break
            self._previous[current] = self._last
            self._last = current
            self.next_cluster = layout.next_cluster(volume, current)
        previous = self._previous.get(cluster)
        return layout.cluster_offset(previous) + layout.cluster_size - SLOT_SIZE if previous is not None else None

    def long_name_entries(self, volume: BinaryIO, offset: int, short_entry: bytes) -> list[dict[str, int | str]]:
        checksum = 0
        for value in short_entry[:11]:
            checksum = ((checksum >> 1) + ((checksum & 1) << 7) + value) & 0xFF
        entries = []
        for ordinal in range(1, _MAX_LONG_NAME_SLOTS + 1):
            previous = self._previous_slot(volume, offset)
            if previous is None:
                break
            offset = previous
            volume.seek(offset)
            entry = volume.read(SLOT_SIZE)
            if (len(entry) != SLOT_SIZE or entry[0] not in (ordinal, ordinal | 0x40)
                    or entry[11:14] != bytes((0x0F, 0, checksum)) or entry[26:28] != b"\0\0"):
                break
            entries.append({"partition_byte_offset": offset, "entry_hex": entry.hex()})
            if entry[0] & 0x40:
                return list(reversed(entries))
        return []
