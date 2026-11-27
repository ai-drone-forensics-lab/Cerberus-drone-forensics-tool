# Reads FAT32 directory entries from raw partition bytes. TSK converts FAT wall-clock times with the
# analysis machine's local time zone, so the original date/time fields are read here instead.
import struct
from dataclasses import dataclass


class FatError(ValueError):
    pass


@dataclass
class DirEntry:
    name: str                 # long name when present, otherwise the 8.3 name
    short_name: str
    long_name: str | None
    attributes: int
    first_cluster: int
    size: int
    wrt_time: int             # DIR_WrtTime, raw u16
    wrt_date: int             # DIR_WrtDate, raw u16
    offset: int               # byte offset of the short entry from the partition start
    lfn_offsets: tuple        # byte offsets of the long-name entries, in on-disk order

    @property
    def is_dir(self):
        return bool(self.attributes & 0x10)


def fat_datetime(date, time):
    """Decodes FAT date/time words into 'YYYY-MM-DD hh:mm:ss' without any time zone."""
    year, month, day = 1980 + (date >> 9), (date >> 5) & 0x0F, date & 0x1F
    hour, minute, sec2 = time >> 11, (time >> 5) & 0x3F, time & 0x1F
    if not (1 <= month <= 12 and 1 <= day <= 31 and hour < 24 and minute < 60 and sec2 < 30):
        raise FatError(f'invalid FAT date/time 0x{date:04x}/0x{time:04x}')
    return f'{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:{sec2 * 2:02d}'


def entry_from_slots(short, offset, long_slots=()):
    """Directory entry from the 32 bytes of a short entry at offset and its long-name entries.

    long_slots: [(offset, 32 bytes)] in on-disk order. Offsets count from the partition start.
    """
    if len(short) != 32 or any(len(s) != 32 for _, s in long_slots):
        raise FatError('a directory entry has 32 bytes')
    base = short[0:8].rstrip(b' ').decode('ascii', 'replace')
    ext = short[8:11].rstrip(b' ').decode('ascii', 'replace')
    short_name = f'{base}.{ext}' if ext else base
    parts = {s[0] & 0x1F: (s[1:11] + s[14:26] + s[28:32]).decode('utf-16-le', 'replace') for _, s in long_slots}
    long_name = ''.join(parts[k] for k in sorted(parts)).split('\x00', 1)[0] if parts else None
    wtime, wdate, hi, lo, size = (struct.unpack_from('<H', short, 22)[0], struct.unpack_from('<H', short, 24)[0],
                                  struct.unpack_from('<H', short, 20)[0], struct.unpack_from('<H', short, 26)[0],
                                  struct.unpack_from('<I', short, 28)[0])
    return DirEntry(long_name or short_name, short_name, long_name, short[11], (hi << 16) | lo, size, wtime, wdate,
                    offset, tuple(o for o, _ in long_slots))


class Fat32:
    def __init__(self, f):
        self.f = f
        bs = self._read(0, 512)
        if bs[510:512] != b'\x55\xaa' or bs[82:90] != b'FAT32   ':
            raise FatError('not a FAT32 boot sector')
        self.bps, self.spc, reserved, nfats = struct.unpack_from('<HBHB', bs, 11)
        fatsz, self.root = struct.unpack_from('<I4xI', bs, 36)
        self.fat_offset = reserved * self.bps
        self.data_offset = (reserved + nfats * fatsz) * self.bps
        self.cluster_size = self.bps * self.spc

    def _read(self, offset, size):
        self.f.seek(offset)
        data = self.f.read(size)
        if len(data) != size:
            raise FatError(f'short read at {offset}')
        return data

    def chain(self, cluster):
        seen = set()
        while 2 <= cluster < 0x0FFFFFF8:
            if cluster in seen:
                raise FatError(f'cluster loop at {cluster}')
            seen.add(cluster)
            yield cluster
            cluster = struct.unpack('<I', self._read(self.fat_offset + cluster * 4, 4))[0] & 0x0FFFFFFF

    def entries(self, cluster):
        long_slots = []
        for c in self.chain(cluster):
            base = self.data_offset + (c - 2) * self.cluster_size
            data = self._read(base, self.cluster_size)
            for i in range(0, len(data), 32):
                e = data[i:i + 32]
                if e[0] == 0x00:
                    return
                if e[0] == 0xE5:
                    long_slots = []
                    continue
                if e[11] == 0x0F:
                    long_slots.append((base + i, e))
                    continue
                yield entry_from_slots(e, base + i, long_slots)
                long_slots = []

    def lookup(self, path):
        """Returns the directory entry for an absolute path such as /ATOM_001/DCIM/PTSC_0005.MP4."""
        parts = [p for p in path.split('/') if p]
        if not parts:
            raise FatError('empty path')
        cluster, entry = self.root, None
        for depth, part in enumerate(parts):
            entry = next((e for e in self.entries(cluster)
                          if part.lower() in (e.name.lower(), e.short_name.lower())), None)
            if entry is None:
                raise FatError(f'{part} not found')
            if depth < len(parts) - 1:
                if not entry.is_dir:
                    raise FatError(f'{part} is not a directory')
                cluster = entry.first_cluster or self.root
        return entry
