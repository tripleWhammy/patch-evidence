"""Where analysed code runs: a subprocess with a scrubbed environment, or a container."""

from __future__ import annotations

import contextlib
import math
import os
import re
import selectors
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

SandboxMode = Literal["auto", "container", "none"]
SECRET_WORDS: tuple[str, ...] = (
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "API_KEY",
    "PRIVATE_KEY",
    "ACCESS_KEY",
    "SSH_AUTH",
)
CONTAINER_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
MAX_OUTPUT_BYTES = 1_000_000
RUNTIMES: tuple[str, ...] = ("docker", "podman")


class SandboxError(Exception):
    """The sandbox itself could not start or be controlled (not: the command failed)."""


@dataclass(frozen=True)
class RunResult:
    returncode: int | None  # None when the command timed out or could not start
    stdout: str
    stderr: str
    timed_out: bool = False
    duration_s: float = 0.0
    truncated: bool = False


Exec = Callable[[Sequence[str], float], RunResult]
"""Runs a container-runtime command line on the host: ``(argv, timeout) -> RunResult``."""


class Sandbox(Protocol):
    kind: Literal["container", "none"]

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        timeout: float,
        env: Mapping[str, str] | None = None,
        max_output: int = MAX_OUTPUT_BYTES,
    ) -> RunResult: ...

    def network_off(self) -> None: ...

    def close(self) -> None: ...


_READ_CHUNK = 65536
_POLL_MAX_S = 0.05
_DRAIN_GRACE_S = 1.0
_START_TIMEOUT_S = 600.0
_CONTROL_TIMEOUT_S = 60.0
_EXEC_BACKSTOP_S = 10.0
_MAX_ERROR_CHARS = 300
_CONTAINER_ID = re.compile(r"[0-9a-fA-F]{12,64}")


def scrubbed_env(environ: Mapping[str, str], tree: Path | None = None) -> dict[str, str]:
    clean = {
        name: value
        for name, value in environ.items()
        if not any(word in name.upper() for word in SECRET_WORDS)
    }
    clean["PYTHONDONTWRITEBYTECODE"] = "1"
    if tree is not None:
        parts: list[str] = []
        if (tree / "src").is_dir():
            parts.append(str(tree / "src"))
        parts.append(str(tree))
        clean["PYTHONPATH"] = os.pathsep.join(parts)
    return clean


def detect_runtime(which: Callable[[str], str | None] | None = None) -> str | None:
    lookup = shutil.which if which is None else which
    for name in RUNTIMES:
        if lookup(name) is not None:
            return name
    return None


def _cut_text(text: str, limit: int) -> tuple[str, bool]:
    """Cut `text` to its first `limit` UTF-8 bytes; say whether anything was cut."""
    data = text.encode("utf-8", errors="replace")
    if len(data) <= limit:
        return text, False
    return data[: max(limit, 0)].decode("utf-8", errors="replace"), True


class _Capture:
    """The first `limit` bytes of one stream; everything after is read and dropped."""

    def __init__(self, limit: int) -> None:
        self.limit = max(limit, 0)
        self.data = bytearray()
        self.cut = False

    def add(self, chunk: bytes) -> None:
        room = self.limit - len(self.data)
        if len(chunk) > room:
            self.cut = True
            chunk = chunk[: max(room, 0)]
        self.data += chunk

    def text(self) -> str:
        return bytes(self.data).decode("utf-8", errors="replace")


def _has_exited(proc: subprocess.Popen[bytes]) -> bool:
    """True once the child has exited. On Linux the child is not reaped yet, so its process
    group id cannot be reused before the group is killed."""
    if proc.returncode is not None:
        return True
    if sys.platform == "linux":
        try:
            info = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            return True
        return info is not None and info.si_pid != 0
    return proc.poll() is not None


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _read_ready(
    selector: selectors.BaseSelector, captures: dict[int, _Capture], wait: float
) -> None:
    for key, _ in selector.select(wait):
        try:
            chunk = os.read(key.fd, _READ_CHUNK)
        except BlockingIOError:
            continue
        except OSError:
            chunk = b""
        if chunk:
            captures[key.fd].add(chunk)
        else:
            selector.unregister(key.fd)


def _execute(
    argv: Sequence[str],
    *,
    cwd: Path | None,
    env: Mapping[str, str],
    timeout: float,
    max_output: int,
) -> RunResult:
    """Run `argv` without a shell in its own session, kill its whole group when it ends or
    times out, and keep at most `max_output` bytes of each stream. Never raises `OSError`."""
    started = time.monotonic()
    if timeout <= 0:
        return RunResult(returncode=None, stdout="", stderr="", timed_out=True)
    try:
        proc = subprocess.Popen(
            list(argv),
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            close_fds=True,
        )
    except OSError as exc:
        where = f" in {cwd}" if cwd is not None else ""
        reason = exc.strerror or str(exc)
        message = f"cannot start {argv[0]}{where}: {reason}"
        if exc.filename is not None and str(exc.filename) not in message:
            message += f": {exc.filename}"
        return RunResult(
            returncode=None,
            stdout="",
            stderr=message,
            duration_s=time.monotonic() - started,
        )

    assert proc.stdout is not None and proc.stderr is not None
    out, err = _Capture(max_output), _Capture(max_output)
    captures = {proc.stdout.fileno(): out, proc.stderr.fileno(): err}
    selector = selectors.DefaultSelector()
    for fd in captures:
        os.set_blocking(fd, False)
        selector.register(fd, selectors.EVENT_READ)
    deadline = started + timeout
    timed_out = False
    try:
        pause = 0.001
        while not _has_exited(proc):
            left = deadline - time.monotonic()
            if left <= 0:
                timed_out = True
                break
            wait = min(left, _POLL_MAX_S)
            if selector.get_map():
                _read_ready(selector, captures, wait)
            else:
                time.sleep(min(wait, pause))
                pause = min(pause * 2, _POLL_MAX_S)
        _kill_group(proc)
        proc.wait()
        grace_end = time.monotonic() + _DRAIN_GRACE_S
        while selector.get_map():
            left = grace_end - time.monotonic()
            if left <= 0:
                break
            _read_ready(selector, captures, left)
    except BaseException:
        _kill_group(proc)
        proc.wait()
        raise
    finally:
        selector.close()
        proc.stdout.close()
        proc.stderr.close()

    return RunResult(
        returncode=None if timed_out else proc.returncode,
        stdout=out.text(),
        stderr=err.text(),
        timed_out=timed_out,
        duration_s=time.monotonic() - started,
        truncated=out.cut or err.cut,
    )


def _host_exec(argv: Sequence[str], timeout: float) -> RunResult:
    """The default `Exec`: runs a runtime command on the host with the tool's own environment."""
    return _execute(
        argv, cwd=None, env=dict(os.environ), timeout=timeout, max_output=MAX_OUTPUT_BYTES
    )


class LocalSandbox:
    kind: Literal["container", "none"] = "none"

    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._environ: dict[str, str] = dict(os.environ if environ is None else environ)
        self._closed = False

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        timeout: float,
        env: Mapping[str, str] | None = None,
        max_output: int = MAX_OUTPUT_BYTES,
    ) -> RunResult:
        if self._closed:
            raise SandboxError("the sandbox is closed")
        if not argv:
            raise ValueError("argv is empty")
        full = scrubbed_env(self._environ, cwd)
        if env is not None:
            full.update(env)
        return _execute(argv, cwd=cwd, env=full, timeout=timeout, max_output=max_output)

    def network_off(self) -> None:
        return None

    def close(self) -> None:
        self._closed = True


def _inside(entry: str, mounts: Sequence[Path]) -> bool:
    if not entry:
        return False
    path = Path(entry)
    return path.is_absolute() and any(path.is_relative_to(mount) for mount in mounts)


class ContainerSandbox:
    kind: Literal["container", "none"] = "container"

    def __init__(
        self,
        runtime: str,
        image: str,
        mounts: Sequence[Path],
        *,
        exec_host: Exec | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        if not image or image.startswith("-"):
            raise SandboxError(f"invalid container image: {image[:_MAX_ERROR_CHARS]!r}")
        for mount in mounts:
            if not mount.is_absolute() or ":" in str(mount):
                raise SandboxError(f"invalid mount: {str(mount)[:_MAX_ERROR_CHARS]!r}")
        self._runtime = runtime
        self._mounts: tuple[Path, ...] = tuple(mounts)
        self._exec: Exec = _host_exec if exec_host is None else exec_host
        self._environ: dict[str, str] = dict({} if environ is None else environ)
        self._lock = threading.Lock()
        self._closed = False
        self._network_cut = False
        self._network_failed = False

        command = [runtime, "run", "-d", "--rm"]
        for mount in self._mounts:
            command += ["-v", f"{mount}:{mount}"]
        command += [image, "sleep", "infinity"]
        try:
            started = self._exec(command, _START_TIMEOUT_S)
        except OSError as exc:
            raise SandboxError(f"{runtime} could not start a container: {exc}") from exc
        container_id = started.stdout.strip()
        if started.returncode != 0 or not _CONTAINER_ID.fullmatch(container_id):
            if started.timed_out:
                why = "timed out"
            elif started.returncode != 0:
                why = f"exit status {started.returncode}"
            else:
                why = "no container id"
            detail = started.stderr.strip()[:_MAX_ERROR_CHARS]
            raise SandboxError(f"{runtime} could not start a container ({why}): {detail}")
        self._id = container_id

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        timeout: float,
        env: Mapping[str, str] | None = None,
        max_output: int = MAX_OUTPUT_BYTES,
    ) -> RunResult:
        with self._lock:
            closed, cut_failed = self._closed, self._network_failed
        if closed:
            raise SandboxError("the sandbox is closed")
        if not argv:
            raise ValueError("argv is empty")
        if cut_failed:
            raise SandboxError("the container network could not be disconnected")
        if timeout <= 0:
            return RunResult(returncode=None, stdout="", stderr="", timed_out=True)

        full = scrubbed_env(self._environ, cwd)
        if env is not None:
            full.update(env)
            if "PATH" in env:
                kept = [e for e in env["PATH"].split(os.pathsep) if _inside(e, self._mounts)]
                full["PATH"] = ":".join([*kept, CONTAINER_PATH])
        program = list(argv)
        if program[0] == sys.executable:
            program[0] = "python"

        command = [self._runtime, "exec", "-w", str(cwd)]
        for name in sorted(full):
            command += ["-e", f"{name}={full[name]}"]
        command.append(self._id)
        if not math.isinf(timeout):
            command += ["timeout", "-s", "KILL", str(math.ceil(timeout))]
        command += program

        result = self._exec(command, timeout + _EXEC_BACKSTOP_S)
        stdout, out_cut = _cut_text(result.stdout, max_output)
        stderr, err_cut = _cut_text(result.stderr, max_output)
        truncated = result.truncated or out_cut or err_cut
        if result.timed_out or (result.returncode == 137 and result.duration_s >= timeout):
            return RunResult(
                returncode=None,
                stdout=stdout,
                stderr=stderr,
                timed_out=True,
                duration_s=result.duration_s,
                truncated=truncated,
            )
        return RunResult(
            returncode=result.returncode,
            stdout=stdout,
            stderr=stderr,
            timed_out=False,
            duration_s=result.duration_s,
            truncated=truncated,
        )

    def network_off(self) -> None:
        with self._lock:
            if self._closed or self._network_cut:
                return
            command = [self._runtime, "network", "disconnect", "bridge", self._id]
            try:
                result = self._exec(command, _CONTROL_TIMEOUT_S)
            except Exception as exc:
                self._network_failed = True
                raise SandboxError(f"could not disconnect the container network: {exc}") from exc
            if result.returncode != 0:
                self._network_failed = True
                detail = result.stderr.strip()[:_MAX_ERROR_CHARS]
                raise SandboxError(f"could not disconnect the container network: {detail}")
            self._network_cut = True
            self._network_failed = False

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            # Removal is best effort: a failure or an exception is swallowed (B08).
            with contextlib.suppress(Exception):
                self._exec([self._runtime, "rm", "-f", self._id], _CONTROL_TIMEOUT_S)


def open_sandbox(
    mode: SandboxMode,
    mounts: Sequence[Path],
    *,
    image: str | None = None,
    which: Callable[[str], str | None] | None = None,
    exec_host: Exec | None = None,
    environ: Mapping[str, str] | None = None,
) -> Sandbox:
    if mode == "none":
        return LocalSandbox(environ)
    if mode not in ("auto", "container"):
        raise ValueError(f"unknown sandbox mode: {mode!r}")
    runtime = detect_runtime(which)
    if runtime is None or not image:
        if mode == "container":
            missing = "no container runtime found" if runtime is None else "no image given"
            raise SandboxError(f"container sandbox requested but {missing}")
        return LocalSandbox(environ)
    return ContainerSandbox(runtime, image, mounts, exec_host=exec_host, environ=environ)
