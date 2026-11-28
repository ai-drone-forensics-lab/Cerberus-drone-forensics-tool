"""Track which CaseSession owns a parser attempt."""
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from tempfile import TemporaryDirectory
import os

CURRENT = ContextVar("case_parse_owner", default=None)
SESSION = ContextVar("case_parse_session", default=None)


@contextmanager
def snapshot_directory(case_id):
    case = SESSION.get()
    if case is not None and case.case_id == case_id:
        with case.execution_context(), case.temporary_directory(case.workspace_root) as scratch:
            yield scratch
    else:
        with TemporaryDirectory(prefix="cerberus-verified-") as scratch:
            yield Path(scratch)


def owner_for(case_id):
    owner = CURRENT.get()
    return owner if owner is not None and owner.get('registered',True) and owner.get('case_id') == str(case_id) else None


def process_token(pid):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel.GetProcessTimes.argtypes = (wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4))
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None if ctypes.get_last_error() == 87 else "unknown"
        try:
            code = wintypes.DWORD()
            if kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259:
                return None
            times = [wintypes.FILETIME() for _ in range(4)]
            if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                return "unknown"
            return str(times[0].dwHighDateTime << 32 | times[0].dwLowDateTime)
        finally:
            kernel.CloseHandle(handle)
    try:
        from pathlib import Path
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except FileNotFoundError:
        return None
    except OSError:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        except PermissionError:
            pass
        return "unknown"


def dead(owner):
    if (type(owner.get('pid')) is not int or not 0 < owner['pid'] <= 0xFFFFFFFF
            or not isinstance(owner.get('process_token'), str)):
        return False
    token = process_token(owner["pid"])
    return token is None or token != "unknown" and owner["process_token"] != "unknown" and token != owner["process_token"]
