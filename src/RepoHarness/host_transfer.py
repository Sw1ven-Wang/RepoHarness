"""Approved Windows transfers. The sandbox never receives a host mount."""
import ctypes
from ctypes import wintypes as wt
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import stat

from .util import RepoError, reserved_name


def local_file(raw):
    path = Path(raw)
    if (not re.fullmatch(r"[a-zA-Z]:", path.drive) or not path.is_absolute()
            or not path.name or not raw.isprintable()
            or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3, 6)):
        raise RepoError("LOCAL_FILE_PATH_REQUIRED")
    for part in path.parts[1:]:
        if (part.startswith(".") or part.endswith((".", " ")) or ":" in part
                or reserved_name(part) or part.lower().startswith("repocode.local.ini")):
            raise RepoError("UNSAFE_HOST_PATH")
    if not path.parent.is_dir() or path.resolve() != path:
        raise RepoError("INVALID_HOST_DIRECTORY")
    return path


@contextmanager
def locked(path, delete=False):
    """Deny concurrent writes/renames; delete through this same handle."""
    import msvcrt
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.restype = wt.HANDLE
    create.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID,
                       wt.DWORD, wt.DWORD, wt.HANDLE]
    h = create(str(path), 0x80000000 | (0x10000 if delete else 0), 1,
               None, 3, 0x00200000, None)
    if h == wt.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    with os.fdopen(msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY), "rb") as f:
        info = os.fstat(f.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise RepoError("UNSAFE_HOST_FILE")
        yield f, kernel, wt.HANDLE(h)


def checksum(f):
    digest = hashlib.sha256()
    for chunk in iter(lambda: f.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def file_id(f):
    info = os.fstat(f.fileno())
    return [info.st_dev, info.st_ino, info.st_ctime_ns]


def track(raw):
    path = local_file(raw)
    with locked(path) as (f, _, _):
        return {"destination": str(path), "sha256": checksum(f), "file_id": file_id(f)}


def transfer(ws, root, state, action, source, destination, *, receipt=None):
    dst = local_file(destination)
    if dst.is_relative_to(state.resolve()) or dst.exists():
        raise RepoError("DESTINATION_EXISTS_OR_PROTECTED")
    if action == "export":
        replica = src = ws.path(source)
    else:
        src = local_file(source)
        if src.is_relative_to(state.resolve()):
            raise RepoError("SOURCE_OUTSIDE_WORKSPACE")
        if receipt and src == Path(receipt["destination"]):
            replica = None
            expected = receipt["sha256"]
        elif src.is_relative_to(root):
            replica = ws.path(src.relative_to(root).as_posix())
        else:
            raise RepoError("SOURCE_OUTSIDE_WORKSPACE")
    if replica is not None:
        if replica.resolve() != replica or not replica.is_file():
            raise RepoError("TASK_FILE_REQUIRED")
        with locked(replica) as (f, _, _):
            expected = checksum(f)
    with locked(src) as (f, kernel, _):
        identity = os.fstat(f.fileno())
        if (replica is None and file_id(f) != receipt.get("file_id")) or checksum(f) != expected:
            raise RepoError("HOST_FILE_CHANGED")
        # Windows copies alternate streams too. Fail atomically on name collision.
        if not kernel.CopyFileW(str(src), str(dst), True):
            raise ctypes.WinError(ctypes.get_last_error())
    with locked(dst) as (out, _, _):
        destination_id = file_id(out)
        if checksum(out) != expected:
            raise RepoError("DESTINATION_VERIFY_FAILED_SOURCE_RETAINED")
        if action == "move":
            with locked(src, delete=True) as (original, kernel, handle):
                if (not os.path.samestat(identity, os.fstat(original.fileno()))
                        or checksum(original) != expected):
                    raise RepoError("HOST_FILE_CHANGED_COPY_RETAINED")
                flag = ctypes.c_ubyte(1)
                if not kernel.SetFileInformationByHandle(handle, 4, ctypes.byref(flag), 1):
                    raise RepoError("COPY_VERIFIED_SOURCE_DELETE_FAILED")
    return {"action": action, "source": str(src), "destination": str(dst),
            "sha256": expected, "file_id": destination_id, "source_removed": action == "move"}
