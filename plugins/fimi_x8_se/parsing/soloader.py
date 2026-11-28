"""Read the Android SoLoader APK dependency cache Parcel v2 layout."""

from dataclasses import dataclass
import struct


_ANDROID_PATH_LIMIT = 4096


@dataclass(frozen=True, slots=True)
class InstallCache:
    apk_path: str
    apk_path_bytes: int
    package_name: str
    package_offset: int
    apk_mtime_ms: int
    apk_mtime_offset: int
    version_code: int


def _read_exact(stream, size, length):
    if not 0 <= length <= size - stream.tell():
        raise ValueError("The SoLoader cache field exceeds the file boundary.")
    data = stream.read(length)
    if len(data) != length:
        raise ValueError("The SoLoader cache field is truncated.")
    return data


def _read_string(stream, size):
    units, = struct.unpack("<i", _read_exact(stream, size, 4))
    if not 1 <= units <= _ANDROID_PATH_LIMIT:
        raise ValueError("The Parcel path length cannot represent an Android filesystem path.")
    value = _read_exact(stream, size, 2 * units)
    if _read_exact(stream, size, 2) != b"\0\0":
        raise ValueError("The Parcel string does not have a UTF-16 NUL terminator.")
    padding = _read_exact(stream, size, (-stream.tell()) % 4)
    path = value.decode("utf-16-le")
    if "\0" in path or any(padding):
        raise ValueError("The Parcel path or its alignment padding is invalid.")
    return path, len(value)


def read_install_cache(stream, size, package):
    """Read the cache from byte zero and return values with their byte locations."""
    tag, = struct.unpack("<i", _read_exact(stream, size, 4))
    if tag != 2:
        raise ValueError("The SoLoader cache does not use Parcel layout v2.")

    apk_path, path_bytes = _read_string(stream, size)
    parts = apk_path.split("/")
    package_prefix = package + "-"
    if (len(parts) < 5 or parts[:3] != ["", "data", "app"] or parts[-1] != "base.apk"
            or any(part in ("", ".", "..") for part in parts[3:])
            or not parts[-2].startswith(package_prefix) or parts[-2] == package_prefix):
        raise ValueError("The cached APK path does not belong to the expected application.")
    package_name = parts[-2].partition("-")[0]
    package_prefix_path = "/".join(parts[:-2]) + "/"
    package_offset = 8 + len(package_prefix_path.encode("utf-16-le"))

    mtime_offset = stream.tell()
    mtime, version_code, directory_state = struct.unpack("<qii", _read_exact(stream, size, 16))
    if directory_state == 2:
        _read_string(stream, size)
        _read_exact(stream, size, 8)
    elif directory_state not in (0, 1):
        raise ValueError("The SoLoader cache native library directory flag is unsupported.")
    if stream.tell() != size:
        raise ValueError("The SoLoader cache contains bytes beyond the declared layout.")
    return InstallCache(apk_path, path_bytes, package_name, package_offset, mtime, mtime_offset, version_code)
