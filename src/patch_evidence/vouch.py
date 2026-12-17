"""The Vouch line: is the pull request's author in the base revision's `VOUCHED.td`?"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Literal

VouchStatus = Literal["vouched", "denounced", "unknown"]
LOCATIONS: tuple[str, ...] = ("VOUCHED.td", ".github/VOUCHED.td")
MAX_VOUCH_BYTES = 1_000_000

_HANDLE = re.compile(r"[A-Za-z0-9-]{1,39}")
_MAX_NAME = 100


def parse(text: str) -> dict[str, VouchStatus]:
    """Parse a Vouch file into `{lower-case handle: "vouched" | "denounced"}`."""
    text = text.removeprefix("﻿")
    entries: dict[str, VouchStatus] = {}
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        entry = line.split(None, 1)[0]
        denounce = entry.startswith("-")
        if denounce:
            entry = entry[1:]
        if ":" in entry:
            platform, _, handle = entry.partition(":")
            if platform.lower() != "github":
                continue
        else:
            handle = entry
        handle = handle.removeprefix("@")
        if _HANDLE.fullmatch(handle) is None:
            continue
        key = handle.lower()
        if denounce:
            entries[key] = "denounced"
        elif key not in entries:
            entries[key] = "vouched"
    return entries


def status_of(entries: dict[str, VouchStatus], author: str) -> VouchStatus:
    """Look `author` up in `entries`; anything not listed is `"unknown"`."""
    name = author.strip()
    name = name.removeprefix("@")
    name = name.lower()
    if not name:
        return "unknown"
    return entries.get(name, "unknown")


def _locate(tree: Path) -> Path | None:
    """Return the first location that is a regular file reached without a link."""
    for location in LOCATIONS:
        current = tree
        parts = location.split("/")
        found = True
        for index, part in enumerate(parts):
            current = current / part
            try:
                info = current.lstat()
            except (FileNotFoundError, NotADirectoryError):
                found = False
                break
            last = index == len(parts) - 1
            if stat.S_ISLNK(info.st_mode):
                found = False
                break
            if last:
                found = stat.S_ISREG(info.st_mode)
            elif not stat.S_ISDIR(info.st_mode):
                found = False
                break
        if found:
            return current
    return None


def _read(path: Path) -> str | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_VOUCH_BYTES:
            return None
        with os.fdopen(fd, "rb", closefd=False) as handle:
            data = handle.read(MAX_VOUCH_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_VOUCH_BYTES:
        return None
    return data.decode("utf-8", errors="replace")


def vouch_record(tree: Path, author: str | None) -> dict[str, object]:
    """The report's `vouch` value for `author`, read from the base `tree`."""
    try:
        path = _locate(tree)
        if path is None:
            return {"present": False}
        text = _read(path)
    except (OSError, ValueError):
        return {"present": False}
    if text is None:
        return {"present": False}
    name = author.strip() if author is not None else ""
    name = name.removeprefix("@")
    if not name:
        return {"present": True, "status": "unknown"}
    shown = name if len(name) <= _MAX_NAME else name[: _MAX_NAME - 1] + "…"
    return {
        "present": True,
        "author": shown,
        "status": status_of(parse(text), name),
    }
