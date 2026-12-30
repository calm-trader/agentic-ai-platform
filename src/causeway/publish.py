"""Build privately. Publish once, using an exclusive copy where links are unavailable."""

from __future__ import annotations

import ctypes
import errno
import os
import shutil
import stat
import sys
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from . import strict


def _exclusive_move(source: Path, target: Path) -> None:
    """Use the system's no-replace directory move. Never fall back to rename."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(bytes(source), bytes(target), 4)  # RENAME_EXCL
    elif sys.platform == "linux" and hasattr(libc, "renameat2"):
        # AT_FDCWD, RENAME_NOREPLACE
        result = libc.renameat2(-100, bytes(source), -100, bytes(target), 1)
    else:
        raise OSError(errno.ENOTSUP, "directory: no exclusive move: publish a file")
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), target)


def _sync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _flush(path: Path, directory: bool) -> None:
    entry = path.lstat()
    if directory and stat.S_ISDIR(entry.st_mode):
        for child in path.iterdir():
            _flush(child, stat.S_ISDIR(child.lstat().st_mode))
    elif directory or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
        raise OSError(f"{path}: wrong kind or linked output: build a fresh file or directory")
    _sync(path)


def _file(source: Path, target: Path) -> None:
    try:
        os.link(source, target)
        return
    except OSError as exc:
        if exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EPERM):
            raise
    # A process death may leave a prefix. Readers must check the complete file.
    with source.open("rb") as reader:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        fd = os.open(target, flags, source.stat().st_mode & 0o777)
        created = os.fstat(fd)
        try:
            with os.fdopen(fd, "wb") as writer:
                shutil.copyfileobj(reader, writer)
                writer.flush()
                os.fsync(fd)
        except BaseException:
            if os.path.samestat(created, target.lstat()):
                target.unlink()
            raise


def publish(target: Path, build: Callable[[Path], None], *,
            kind: Literal["file", "directory"], replace_owned: bool = False) -> Path:
    """The builder creates the supplied path and closes every writer before returning.

    Only a mutable fixture may opt into replacement. Its writers must all use this lock.
    An error syncing the parent after publication leaves the completed result in place.
    """
    strict.boolean(replace_owned, "replace_owned")
    directory = kind == "directory"
    if kind not in ("directory", "file") or (directory and replace_owned):
        strict.fail("kind", "invalid publication: replace only an owned file")
    with ExitStack() as stack:
        prior = None
        if replace_owned and os.path.lexists(target):
            import fcntl

            if not stat.S_ISREG(target.lstat().st_mode):
                raise FileExistsError(target)
            prior = os.open(target, os.O_RDONLY | os.O_NOFOLLOW)
            stack.callback(os.close, prior)
            fcntl.flock(prior, fcntl.LOCK_EX)
        folder = stack.enter_context(TemporaryDirectory(dir=target.parent))
        source = Path(folder) / target.name
        strict.sync(build, "build")(source)
        _flush(source, directory)
        if prior is not None:
            if not os.path.samestat(os.fstat(prior), target.lstat()):
                raise FileExistsError(target)
            mode = stat.S_IMODE(source.stat().st_mode) & os.fstat(prior).st_mode & 0o777
            source.chmod(mode)
            _sync(source)
            os.replace(source, target)
        elif directory:
            _exclusive_move(source, target)
        else:
            _file(source, target)
        _sync(target.parent)
    return target
