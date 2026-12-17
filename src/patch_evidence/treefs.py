"""Host-side file access below an analysed tree that never goes through a link.

Code from the pull request runs in the base and head trees: in a container that outlives each
command, or on the host. It can put a link anywhere in a tree, and change the tree at any time,
including while the host is reading or writing it. So every host-side read, write, copy, mkdir
and unlink of a path below a tree goes through this module:

- the path is relative, and walked one folder at a time from a descriptor of the tree's root,
  each folder opened with ``O_NOFOLLOW``: a link in any component is refused, not followed, and
  a folder swapped for a link after it was opened is never looked at again;
- the last step works on its parent folder's descriptor (``dir_fd``), never on a path string;
- a file is read only if it is a regular file, checked on the open descriptor (a pipe, socket or
  device node the pull request made is never opened for reading where the platform allows);
- a file is written by creating a new file next to it and renaming it into place, so whatever
  is at the name (a link, a hard link to something else) is replaced, never written through.

The tree's root itself is made by the tool and is trusted. Every error is an ``OSError``.
"""

from __future__ import annotations

import errno
import os
import secrets
import shutil
import stat
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW | _CLOEXEC
_ROOT_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _CLOEXEC
_READ_FLAGS = os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | _CLOEXEC
_NEW_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC
_O_PATH = getattr(os, "O_PATH", 0)
_PROC_FD = Path("/proc/self/fd")
_CHUNK = 1 << 20


class UnsafePath(OSError):
    """The path is absolute, empty, climbs out with ``..``, or names something that is not a
    regular file where one is needed."""


def parts(rel: str | PurePosixPath) -> list[str]:
    """The components of a relative path below a tree; ``UnsafePath`` when it has none or could
    leave the tree."""
    text = str(rel)
    if not text or "\x00" in text or text.startswith("/"):
        raise UnsafePath(errno.EINVAL, "not a relative path below the tree", text)
    out = [part for part in text.split("/") if part not in ("", ".")]
    if not out or ".." in out:
        raise UnsafePath(errno.EINVAL, "not a relative path below the tree", text)
    return out


def _open_dir(parent: int, name: str, *, create: bool) -> int:
    try:
        return os.open(name, _DIR_FLAGS, dir_fd=parent)
    except FileNotFoundError:
        if not create:
            raise
    try:
        os.mkdir(name, 0o777, dir_fd=parent)
    except FileExistsError:
        pass
    return os.open(name, _DIR_FLAGS, dir_fd=parent)


@contextmanager
def _folder(tree: Path, names: list[str], *, create: bool = False) -> Generator[int]:
    """A descriptor of ``tree/names...``, reached without following a link."""
    fd = os.open(tree, _ROOT_FLAGS)
    try:
        for name in names:
            child = _open_dir(fd, name, create=create)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def parent(
    tree: Path, rel: str | PurePosixPath, *, create: bool = False
) -> Generator[tuple[int, str]]:
    """``(descriptor of the folder holding rel, rel's last component)``.

    With ``create``, missing folders on the way are made.
    """
    names = parts(rel)
    with _folder(tree, names[:-1], create=create) as fd:
        yield fd, names[-1]


def _open_regular(folder: int, name: str) -> int:
    """A read descriptor of the regular file ``name`` in ``folder``; never follows a link.

    Where ``O_PATH`` and ``/proc/self/fd`` exist the file is first held without being opened, its
    type checked, and the very same file then reopened for reading, so a device node or pipe is
    never opened even if it is swapped in after the check.
    """
    if _O_PATH and _PROC_FD.is_dir():
        handle = os.open(name, _O_PATH | _NOFOLLOW | _CLOEXEC, dir_fd=folder)
        try:
            if not stat.S_ISREG(os.fstat(handle).st_mode):
                raise UnsafePath(errno.EINVAL, "not a regular file", name)
            fd = os.open(_PROC_FD / str(handle), os.O_RDONLY | _CLOEXEC)
        finally:
            os.close(handle)
    else:
        before = os.stat(name, dir_fd=folder, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode):
            raise UnsafePath(errno.EINVAL, "not a regular file", name)
        fd = os.open(name, _READ_FLAGS, dir_fd=folder)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise UnsafePath(errno.EINVAL, "not a regular file", name)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _copy_fd(source: int, sink: Callable[[bytes], object], limit: int | None) -> None:
    total = 0
    while True:
        chunk = os.read(source, _CHUNK)
        if not chunk:
            return
        total += len(chunk)
        if limit is not None and total > limit:
            raise OSError(errno.EFBIG, f"larger than {limit} bytes")
        sink(chunk)


def read_bytes(tree: Path, rel: str | PurePosixPath, *, limit: int | None = None) -> bytes:
    """The bytes of the regular file ``tree/rel``; ``OSError`` for a link, a non-regular file,
    or (with ``limit``) a file larger than ``limit`` bytes."""
    out = bytearray()
    with parent(tree, rel) as (folder, name):
        fd = _open_regular(folder, name)
    try:
        _copy_fd(fd, out.extend, limit)
    finally:
        os.close(fd)
    return bytes(out)


def is_regular_file(tree: Path, rel: str | PurePosixPath) -> bool:
    """True when ``tree/rel`` is a regular file reached without a link."""
    try:
        with parent(tree, rel) as (folder, name):
            return stat.S_ISREG(os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode)
    except OSError:
        return False


def copy_out(tree: Path, rel: str | PurePosixPath, dest: Path) -> None:
    """Copy the regular file ``tree/rel`` to ``dest``, a host path outside every tree."""
    with parent(tree, rel) as (folder, name):
        fd = _open_regular(folder, name)
    try:
        with dest.open("xb") as handle:
            _copy_fd(fd, handle.write, None)
    finally:
        os.close(fd)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def write_bytes(
    tree: Path, rel: str | PurePosixPath, data: bytes, *, create_parents: bool = False
) -> None:
    """Make ``tree/rel`` a regular file holding ``data``.

    A new file is written next to it and renamed over the name, so a link or a hard link there is
    replaced, not written through. A regular file that was there keeps its permission bits.
    """
    with parent(tree, rel, create=create_parents) as (folder, name):
        mode: int | None = None
        try:
            old = os.stat(name, dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            if stat.S_ISREG(old.st_mode):
                mode = stat.S_IMODE(old.st_mode) & 0o777
        temporary = f".patch-evidence-tmp-{secrets.token_hex(8)}"
        fd = os.open(temporary, _NEW_FLAGS, 0o666, dir_fd=folder)
        try:
            try:
                _write_all(fd, data)
                if mode is not None:
                    os.fchmod(fd, mode)
            finally:
                os.close(fd)
            os.replace(temporary, name, src_dir_fd=folder, dst_dir_fd=folder)
        except BaseException:
            try:
                os.unlink(temporary, dir_fd=folder)
            except OSError:
                pass
            raise


def copy(source_tree: Path, dest_tree: Path, rel: str | PurePosixPath) -> None:
    """Copy the regular file ``rel`` from one tree to the same place in another, making the
    folders on the way."""
    write_bytes(dest_tree, rel, read_bytes(source_tree, rel), create_parents=True)


def makedirs(tree: Path, rel: str | PurePosixPath) -> None:
    """Make the folder ``tree/rel`` and any missing folders on the way."""
    with _folder(tree, parts(rel), create=True):
        pass


def unlink(tree: Path, rel: str | PurePosixPath, *, missing_ok: bool = True) -> None:
    """Remove the file or link ``tree/rel`` (the link itself, never its target)."""
    try:
        with parent(tree, rel) as (folder, name):
            os.unlink(name, dir_fd=folder)
    except FileNotFoundError:
        if not missing_ok:
            raise


def remove(tree: Path, rel: str | PurePosixPath) -> None:
    """Remove whatever is at ``tree/rel``: a file, a link (not its target) or a whole folder.

    Nothing there is not an error.
    """
    try:
        with parent(tree, rel) as (folder, name):
            info = os.stat(name, dir_fd=folder, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                # rmtree with dir_fd works on descriptors and does not follow links.
                shutil.rmtree(name, dir_fd=folder)
            else:
                os.unlink(name, dir_fd=folder)
    except FileNotFoundError:
        pass


def walk(tree: Path, rel: str | PurePosixPath = ".") -> Iterator[tuple[str, list[str], list[str]]]:
    """Walk the folder ``tree/rel`` top-down without following links, like ``os.walk``.

    Yields ``(folder below the tree, sub-folders, regular files)``, names sorted; links and
    anything that is neither a folder nor a regular file are left out. Removing names from the
    sub-folder list in place prunes the walk. Each folder is reached afresh from the tree's root,
    so a folder swapped for a link during the walk is refused, and depth costs no descriptors.
    """
    top = [] if str(rel) in ("", ".") else parts(rel)
    pending: list[list[str]] = [top]
    while pending:
        names = pending.pop()
        folders: list[str] = []
        files: list[str] = []
        try:
            with _folder(tree, names) as fd, os.scandir(fd) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            folders.append(entry.name)
                        elif entry.is_file(follow_symlinks=False):
                            files.append(entry.name)
                    except OSError:
                        continue
        except OSError:
            if names is top:
                raise
            continue
        folders.sort()
        files.sort()
        yield "/".join(names) or ".", folders, files
        pending.extend([*names, name] for name in reversed(folders))
