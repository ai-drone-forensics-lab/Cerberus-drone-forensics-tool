"""Keep the ULog probe available at its original import path."""

from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from .catalog import _HOVER_ULOG_BLOCK_BYTES as _BLOCK_BYTES
from .catalog import _HOVER_ULOG_MAX_BYTES as _MAX_BYTES
from .catalog import hover_ulog_check as _catalog_check
from .models import FormatProbe


def hover_ulog_check(variant: str) -> Callable[[BinaryIO, Path], FormatProbe]:
    return _catalog_check(variant, max_bytes=_MAX_BYTES, block_bytes=_BLOCK_BYTES)
