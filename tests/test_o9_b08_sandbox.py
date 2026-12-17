"""Bead B08, the sandbox, and acceptance test O9-AC-18."""

from __future__ import annotations

import json
import math
import os
import sys
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from patch_evidence.sandbox import (
    CONTAINER_PATH,
    MAX_OUTPUT_BYTES,
    RUNTIMES,
    SECRET_WORDS,
    ContainerSandbox,
    LocalSandbox,
    RunResult,
    SandboxError,
    detect_runtime,
    open_sandbox,
    scrubbed_env,
)

PY = sys.executable
IMAGE = "ghcr.io/example/patch-evidence-sandbox@sha256:" + "ab" * 32
CONTAINER_ID = "0f" * 32
DUMP_ENV = "import json, os; print(json.dumps(dict(os.environ)))"
SECRETS = {
    "GITHUB_TOKEN": "ghp_live_value_1",
    "MY_API_KEY": "live_value_2",
    "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "live_value_3",
    "aws_secret_access_key": "live_value_4",
    "DB_PASSWORD": "live_value_5",
}
# A grandchild that appends to a file every 20 ms, for at most 20 seconds.
BEAT = (
    "import sys, time\n"
    "end = time.time() + 20\n"
    "while time.time() < end:\n"
    "    with open(sys.argv[1], 'a') as handle:\n"
    "        handle.write('x')\n"
    "    time.sleep(0.02)\n"
)
# Starts the grandchild, waits until it beats, says so, then runs the code in argv[3].
SPAWN_THEN = (
    "import os, subprocess, sys, time\n"
    "subprocess.Popen([sys.executable, '-c', sys.argv[2], sys.argv[1]])\n"
    "while not os.path.exists(sys.argv[1]):\n"
    "    time.sleep(0.01)\n"
    "print('ready', flush=True)\n"
    "exec(sys.argv[3])\n"
)


def _path_only() -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}


def _stops_beating(beat: Path) -> bool:
    time.sleep(0.2)
    size = beat.stat().st_size
    time.sleep(0.4)
    return beat.stat().st_size == size


class Host:
    """A recording stand-in for the container runtime's command line (the `exec_host` hook)."""

    def __init__(self, script: Callable[[list[str]], RunResult | None] | None = None) -> None:
        self.commands: list[list[str]] = []
        self.timeouts: list[float] = []
        self.script = script

    def __call__(self, argv: Sequence[str], timeout: float) -> RunResult:
        line = list(argv)
        self.commands.append(line)
        self.timeouts.append(timeout)
        if self.script is not None:
            answer = self.script(line)
            if answer is not None:
                return answer
        if line[1] == "run":
            return RunResult(returncode=0, stdout=CONTAINER_ID + "\n", stderr="")
        return RunResult(returncode=0, stdout="", stderr="")

    def verbs(self) -> list[str]:
        return [line[1] for line in self.commands]


def _fail_verb(verb: str, result: RunResult) -> Callable[[list[str]], RunResult | None]:
    return lambda line: result if line[1] == verb else None


def test_o9_ac18_tokens_are_absent_and_the_network_is_cut_before_tests_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. A real child of the scrubbed subprocess sandbox sees no token-like variable.
    given = {**_path_only(), **SECRETS, "KEEP_ME": "kept"}
    explicit = open_sandbox("none", [tmp_path], environ=given)
    seen = explicit.run([PY, "-c", DUMP_ENV], cwd=tmp_path, timeout=60)
    assert seen.returncode == 0
    child_env = json.loads(seen.stdout)
    assert child_env["KEEP_ME"] == "kept"
    assert not set(SECRETS) & set(child_env)
    assert not any(word in name.upper() for name in child_env for word in SECRET_WORDS)
    assert not any(value in seen.stdout + seen.stderr for value in SECRETS.values())

    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    inherited = LocalSandbox().run([PY, "-c", DUMP_ENV], cwd=tmp_path, timeout=60)
    assert inherited.returncode == 0
    assert not set(SECRETS) & set(json.loads(inherited.stdout))
    assert not any(value in inherited.stdout for value in SECRETS.values())

    # 2. In a container the network is disconnected after install and before any test command.
    host = Host()
    box = ContainerSandbox("docker", IMAGE, [tmp_path], exec_host=host, environ=given)
    box.run(["pip", "install", "-e", "."], cwd=tmp_path, timeout=60)
    box.network_off()
    box.run(["python", "-m", "pytest"], cwd=tmp_path, timeout=60)
    assert host.verbs() == ["run", "exec", "network", "exec"]
    assert host.commands[2] == ["docker", "network", "disconnect", "bridge", CONTAINER_ID]
    assert "pytest" in host.commands[3] and "pytest" not in host.commands[1]
    assert not any(
        value in part for line in host.commands for part in line for value in SECRETS.values()
    )

    # 3. If the network cannot be cut, nothing more runs.
    refusing = Host(_fail_verb("network", RunResult(1, "", "Error: no such network")))
    stuck = ContainerSandbox("docker", IMAGE, [tmp_path], exec_host=refusing)
    with pytest.raises(SandboxError):
        stuck.network_off()
    with pytest.raises(SandboxError):
        stuck.run(["python", "-m", "pytest"], cwd=tmp_path, timeout=60)
    assert refusing.verbs() == ["run", "network"]


def test_o9_b08_scrubbed_env_drops_every_secret_like_name() -> None:
    environ = {
        "PATH": "/usr/bin",
        "HOME": "/home/u",
        "LANG": "C.UTF-8",
        "GITHUB_SHA": "abc",
        "GITHUB_ACTIONS": "true",
        "ACTIONS_RUNTIME_TOKEN": "s",
        "PGPASSWD": "s",
        "GOOGLE_APPLICATION_CREDENTIALS": "/key.json",
        "Ssh_Private_Key": "s",
        "TOKENIZERS_PARALLELISM": "false",
        **SECRETS,
    }
    for word in SECRET_WORDS:
        environ[f"X_{word}_Y"] = "s"
        environ[word.lower()] = "s"
    before = dict(environ)

    clean = scrubbed_env(environ)

    assert environ == before
    assert clean == {
        "PATH": "/usr/bin",
        "HOME": "/home/u",
        "LANG": "C.UTF-8",
        "GITHUB_SHA": "abc",
        "GITHUB_ACTIONS": "true",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def test_o9_b08_scrubbed_env_is_pure_and_puts_the_tree_first_on_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("O9_B08_ONLY_IN_OS_ENVIRON", "1")
    monkeypatch.setenv("PYTHONPATH", "/from/os/environ")
    plain, with_src, file_src = tmp_path / "plain", tmp_path / "with_src", tmp_path / "file_src"
    plain.mkdir()
    (with_src / "src").mkdir(parents=True)
    file_src.mkdir()
    (file_src / "src").write_text("not a folder\n", encoding="utf-8")

    assert scrubbed_env({}) == {"PYTHONDONTWRITEBYTECODE": "1"}
    assert scrubbed_env({"PYTHONPATH": "/inherited"})["PYTHONPATH"] == "/inherited"
    assert scrubbed_env({"PYTHONPATH": "/inherited"}, plain)["PYTHONPATH"] == str(plain)
    assert scrubbed_env({}, with_src)["PYTHONPATH"] == f"{with_src / 'src'}{os.pathsep}{with_src}"
    assert scrubbed_env({}, file_src)["PYTHONPATH"] == str(file_src)
    assert scrubbed_env({"PYTHONDONTWRITEBYTECODE": "0"})["PYTHONDONTWRITEBYTECODE"] == "1"


def test_o9_b08_detect_runtime_takes_the_first_runtime_found() -> None:
    asked: list[str] = []

    def only_podman(name: str) -> str | None:
        asked.append(name)
        return "/usr/bin/podman" if name == "podman" else None

    assert detect_runtime(lambda name: None) is None
    assert detect_runtime(lambda name: f"/usr/bin/{name}") == RUNTIMES[0] == "docker"
    assert detect_runtime(only_podman) == "podman"
    assert set(asked) <= set(RUNTIMES)


def test_o9_b08_local_run_starts_the_command_without_a_shell(tmp_path: Path) -> None:
    code = (
        "import os, sys\n"
        "print(os.getcwd())\n"
        "print(sys.argv[1])\n"
        "print(repr(sys.stdin.read()))\n"
        "print('to stderr', file=sys.stderr)\n"
        "sys.exit(3)\n"
    )
    hostile = "$HOME; echo hi && `id` > out.txt"
    box = LocalSandbox(_path_only())

    result = box.run([PY, "-c", code, hostile], cwd=tmp_path, timeout=60)

    lines = result.stdout.splitlines()
    assert Path(lines[0]).resolve() == tmp_path.resolve()
    assert lines[1] == hostile
    assert lines[2] == "''"  # stdin is empty, not the terminal
    assert result.stderr.strip() == "to stderr"
    assert (result.returncode, result.timed_out, result.truncated) == (3, False, False)
    assert not (tmp_path / "out.txt").exists()
    assert box.kind == "none"
    slow = box.run([PY, "-c", "import time; time.sleep(0.3)"], cwd=tmp_path, timeout=60)
    assert slow.returncode == 0 and 0.25 <= slow.duration_s < 30


def test_o9_b08_local_timeout_kills_a_child_that_ignores_sigterm(tmp_path: Path) -> None:
    code = (
        "import signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "print('started', flush=True)\n"
        "time.sleep(30)\n"
    )
    started = time.monotonic()

    result = LocalSandbox(_path_only()).run([PY, "-c", code], cwd=tmp_path, timeout=1.0)

    elapsed = time.monotonic() - started
    assert result.timed_out is True and result.returncode is None
    assert "started" in result.stdout  # output written before the kill is kept
    assert elapsed < 6
    assert 0.9 <= result.duration_s <= elapsed + 0.1


def test_o9_b08_local_timeout_kills_grandchildren_too(tmp_path: Path) -> None:
    beat = tmp_path / "beat"
    argv = [PY, "-c", SPAWN_THEN, str(beat), BEAT, "time.sleep(30)"]
    started = time.monotonic()

    result = LocalSandbox(_path_only()).run(argv, cwd=tmp_path, timeout=1.0)

    assert result.timed_out is True
    assert "ready" in result.stdout
    assert time.monotonic() - started < 6
    assert _stops_beating(beat)


def test_o9_b08_local_run_kills_what_the_command_left_in_the_background(tmp_path: Path) -> None:
    beat = tmp_path / "beat"
    argv = [PY, "-c", SPAWN_THEN, str(beat), BEAT, "sys.exit(0)"]
    started = time.monotonic()

    result = LocalSandbox(_path_only()).run(argv, cwd=tmp_path, timeout=60)

    assert (result.returncode, result.timed_out) == (0, False)
    assert "ready" in result.stdout
    assert time.monotonic() - started < 10  # did not wait for the 20-second background process
    assert _stops_beating(beat)


def test_o9_b08_local_run_does_not_hang_on_a_process_that_left_the_group(tmp_path: Path) -> None:
    code = (
        "import subprocess, sys\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'],"
        " start_new_session=True)\n"
        "print('spawned', flush=True)\n"
    )
    started = time.monotonic()

    result = LocalSandbox(_path_only()).run([PY, "-c", code], cwd=tmp_path, timeout=60)

    assert (result.returncode, result.timed_out) == (0, False)
    assert "spawned" in result.stdout
    assert time.monotonic() - started < 10


def test_o9_b08_local_output_is_cut_at_the_cap_and_the_child_still_finishes(
    tmp_path: Path,
) -> None:
    box = LocalSandbox(_path_only())
    loud = (
        "import sys\n"
        "sys.stdout.write('a' * 3_000_000)\n"
        "sys.stdout.flush()\n"
        "sys.stderr.write('b' * 2000)\n"
    )

    cut = box.run([PY, "-c", loud], cwd=tmp_path, timeout=60, max_output=1000)
    exact = box.run(
        [PY, "-c", "import sys; sys.stdout.write('a' * 1000)"],
        cwd=tmp_path,
        timeout=60,
        max_output=1000,
    )
    wide = box.run(
        [PY, "-c", "import sys; sys.stdout.buffer.write('é'.encode() * 1000)"],
        cwd=tmp_path,
        timeout=60,
        max_output=1001,
    )
    default = box.run(
        [PY, "-c", f"import sys; sys.stdout.write('a' * {MAX_OUTPUT_BYTES + 5})"],
        cwd=tmp_path,
        timeout=60,
    )

    assert cut.returncode == 0  # the pipe was drained: the child was not blocked or killed
    assert (cut.stdout, cut.stderr, cut.truncated) == ("a" * 1000, "b" * 1000, True)
    assert (exact.stdout, exact.truncated) == ("a" * 1000, False)
    assert wide.stdout == "é" * 500 + "�" and wide.truncated is True
    assert len(default.stdout) == MAX_OUTPUT_BYTES and default.truncated is True


def test_o9_b08_local_run_reports_a_command_that_cannot_start(tmp_path: Path) -> None:
    box = LocalSandbox(_path_only())
    plain = tmp_path / "plain.txt"
    plain.write_text("not a program\n", encoding="utf-8")

    missing = box.run(["patch-evidence-no-such-program", "arg"], cwd=tmp_path, timeout=60)
    not_executable = box.run([str(plain)], cwd=tmp_path, timeout=60)
    no_folder = box.run([PY, "-c", "print(1)"], cwd=tmp_path / "gone", timeout=60)

    assert (missing.returncode, missing.timed_out, missing.stdout) == (None, False, "")
    assert "patch-evidence-no-such-program" in missing.stderr
    assert (not_executable.returncode, not_executable.timed_out) == (None, False)
    assert "plain.txt" in not_executable.stderr
    assert (no_folder.returncode, no_folder.timed_out) == (None, False)
    assert "gone" in no_folder.stderr
    with pytest.raises(ValueError):
        box.run([], cwd=tmp_path, timeout=60)


def test_o9_b08_local_env_is_the_scrubbed_snapshot_with_the_callers_values_on_top(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("O9_B08_HOST_ONLY", "1")
    (tmp_path / "src").mkdir()
    environ = {**_path_only(), "KEEP": "1", "PYTHONPATH": "/inherited", "NPM_TOKEN": "s"}
    box = LocalSandbox(environ)
    environ["ADDED_LATER"] = "x"

    first = box.run(
        [PY, "-c", DUMP_ENV], cwd=tmp_path, timeout=60, env={"EXTRA": "yes", "KEEP": "2"}
    )
    second = box.run([PY, "-c", DUMP_ENV], cwd=tmp_path, timeout=60, env={"PYTHONPATH": "/own"})

    seen = json.loads(first.stdout)
    assert (seen["EXTRA"], seen["KEEP"], seen["PYTHONDONTWRITEBYTECODE"]) == ("yes", "2", "1")
    assert seen["PYTHONPATH"] == f"{tmp_path / 'src'}{os.pathsep}{tmp_path}"
    assert not {"ADDED_LATER", "O9_B08_HOST_ONLY", "NPM_TOKEN"} & set(seen)
    again = json.loads(second.stdout)
    assert (again["PYTHONPATH"], again["KEEP"]) == ("/own", "1")
    assert "EXTRA" not in again


def test_o9_b08_local_output_that_is_not_utf8_is_replaced_not_fatal(tmp_path: Path) -> None:
    code = (
        "import sys\n"
        "sys.stdout.buffer.write(b'caf\\xe9\\r\\nline\\rend')\n"
        "sys.stderr.buffer.write(b'\\xff\\xfeerr')\n"
    )

    result = LocalSandbox(_path_only()).run([PY, "-c", code], cwd=tmp_path, timeout=60)

    assert result.returncode == 0
    assert result.stdout == "caf�\r\nline\rend"
    assert result.stderr == "��err"


def test_o9_b08_local_timeout_of_zero_starts_nothing_and_infinity_means_no_limit(
    tmp_path: Path,
) -> None:
    box = LocalSandbox(_path_only())
    marker = tmp_path / "ran"
    argv = [PY, "-c", "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('x')", str(marker)]

    for spent in (0, 0.0, -1.5):
        result = box.run(argv, cwd=tmp_path, timeout=spent)
        assert (result.returncode, result.timed_out) == (None, True)
        assert not marker.exists()
    unlimited = box.run(argv, cwd=tmp_path, timeout=math.inf)

    assert (unlimited.returncode, unlimited.timed_out) == (0, False)
    assert marker.exists()


def test_o9_b08_local_runs_in_two_threads_do_not_mix_their_output(tmp_path: Path) -> None:
    box = LocalSandbox(_path_only())
    code = (
        "import sys\n"
        "for _ in range(400):\n"
        "    print(sys.argv[1] * 50)\n"
        "print(sys.argv[1], file=sys.stderr)\n"
    )

    def work(tag: str) -> RunResult:
        return box.run([PY, "-c", code, tag], cwd=tmp_path, timeout=60)

    tags = ["a", "b", "c", "d"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(work, tags))

    for tag, result in zip(tags, results, strict=True):
        assert result.returncode == 0
        assert result.stdout == (tag * 50 + "\n") * 400
        assert result.stderr.strip() == tag


def test_o9_b08_local_network_off_is_a_no_op_and_close_ends_the_sandbox(tmp_path: Path) -> None:
    box = LocalSandbox(_path_only())

    box.network_off()
    box.network_off()
    assert box.run([PY, "-c", "print('still runs')"], cwd=tmp_path, timeout=60).returncode == 0
    box.close()
    box.close()

    with pytest.raises(SandboxError):
        box.run([PY, "-c", "print(1)"], cwd=tmp_path, timeout=60)


def test_o9_b08_container_start_command_is_exact(tmp_path: Path) -> None:
    base, head = tmp_path / "base", tmp_path / "head"
    host = Host()

    box = ContainerSandbox("podman", IMAGE, [base, head], exec_host=host)

    assert box.kind == "container"
    assert host.commands == [
        ["podman", "run", "-d", "--rm", "-v", f"{base}:{base}", "-v", f"{head}:{head}"]
        + [IMAGE, "sleep", "infinity"]
    ]
    assert host.timeouts[0] > 0
    bare = Host()
    ContainerSandbox("docker", IMAGE, [], exec_host=bare)
    assert bare.commands == [["docker", "run", "-d", "--rm", IMAGE, "sleep", "infinity"]]


@pytest.mark.parametrize(
    "answer",
    [
        RunResult(125, "", "docker: Error response from daemon: pull access denied"),
        RunResult(0, "", ""),
        RunResult(0, "this is not an id\n", ""),
        RunResult(0, "--privileged\n", ""),
        RunResult(None, "", "", timed_out=True),
        RunResult(None, "", "docker: command not found"),
    ],
)
def test_o9_b08_container_that_does_not_start_is_a_sandbox_error(
    tmp_path: Path, answer: RunResult
) -> None:
    host = Host(_fail_verb("run", answer))

    with pytest.raises(SandboxError) as caught:
        ContainerSandbox("docker", IMAGE, [tmp_path], exec_host=host)

    assert host.verbs() == ["run"]
    assert len(str(caught.value)) < 1000
    long_error = Host(_fail_verb("run", RunResult(1, "", "#" * 50_000)))
    with pytest.raises(SandboxError) as caught:
        ContainerSandbox("docker", IMAGE, [tmp_path], exec_host=long_error)
    assert str(caught.value).count("#") <= 300


@pytest.mark.parametrize(
    ("image", "mounts"),
    [
        ("", ["/work/tree"]),
        ("--privileged", ["/work/tree"]),
        ("-v/:/host", []),
        (IMAGE, ["relative/tree"]),
        (IMAGE, ["/work/tree", "/work/a:b"]),
    ],
)
def test_o9_b08_container_arguments_are_checked_before_anything_is_sent(
    image: str, mounts: list[str]
) -> None:
    host = Host()

    with pytest.raises(SandboxError):
        ContainerSandbox("docker", image, [Path(m) for m in mounts], exec_host=host)

    assert host.commands == []


def test_o9_b08_container_exec_command_is_exact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("O9_B08_HOST_ONLY", "1")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_live_value_1")
    head = tmp_path / "head"
    (head / "src").mkdir(parents=True)
    answer = RunResult(3, "out", "err", duration_s=1.5)
    host = Host(_fail_verb("exec", answer))
    box = ContainerSandbox("docker", IMAGE, [head], exec_host=host)

    result = box.run(
        ["python", "-m", "pytest", "-q"], cwd=head, timeout=30, env={"EXTRA": "1", "A_FIRST": "x y"}
    )

    assert host.commands[-1] == [
        *["docker", "exec", "-w", str(head)],
        *["-e", "A_FIRST=x y", "-e", "EXTRA=1", "-e", "PYTHONDONTWRITEBYTECODE=1"],
        *["-e", f"PYTHONPATH={head / 'src'}{os.pathsep}{head}"],
        *[CONTAINER_ID, "timeout", "-s", "KILL", "30", "python", "-m", "pytest", "-q"],
    ]
    assert host.timeouts[-1] >= 30
    assert (result.returncode, result.stdout, result.stderr) == (3, "out", "err")
    assert (result.timed_out, result.truncated) == (False, False)

    passing = ContainerSandbox(
        "docker", IMAGE, [head], exec_host=host, environ={"LANG": "C.UTF-8", **SECRETS}
    )
    passing.run(["true"], cwd=tmp_path, timeout=0.2)
    assert host.commands[-1] == [
        *["docker", "exec", "-w", str(tmp_path)],
        *["-e", "LANG=C.UTF-8", "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", f"PYTHONPATH={tmp_path}"],
        *[CONTAINER_ID, "timeout", "-s", "KILL", "1", "true"],
    ]
    with pytest.raises(ValueError):
        box.run([], cwd=head, timeout=30)


def test_o9_b08_container_run_maps_the_host_interpreter_and_path(tmp_path: Path) -> None:
    head = tmp_path / "head"
    head.mkdir()
    host = Host()
    box = ContainerSandbox("docker", IMAGE, [head], exec_host=host)
    venv_bin = head / ".patch-evidence-venv" / "bin"
    host_path = os.pathsep.join([str(venv_bin), "/host/only/bin", "/usr/bin"])

    box.run([PY, "-m", "pytest", PY], cwd=head, timeout=30, env={"PATH": host_path})

    sent = host.commands[-1]
    assert sent[sent.index("KILL") + 2 :] == ["python", "-m", "pytest", PY]
    assert f"PATH={venv_bin}:{CONTAINER_PATH}" in sent
    assert not any(item.startswith("PATH=") and "/host/only/bin" in item for item in sent)


def test_o9_b08_container_run_reports_a_timeout_and_cuts_output(tmp_path: Path) -> None:
    answers: list[RunResult] = []
    host = Host(lambda line: answers.pop(0) if line[1] == "exec" and answers else None)
    box = ContainerSandbox("docker", IMAGE, [tmp_path], exec_host=host)

    answers.append(RunResult(None, "partial", "", timed_out=True, duration_s=11.2))
    host_timed_out = box.run(["sleep", "99"], cwd=tmp_path, timeout=1.2)
    assert host.commands[-1][-6:] == ["timeout", "-s", "KILL", "2", "sleep", "99"]
    answers.append(RunResult(137, "partial", "", duration_s=2.0))
    killed_inside = box.run(["sleep", "99"], cwd=tmp_path, timeout=1.2)
    answers.append(RunResult(137, "", "", duration_s=0.2))
    died_early = box.run(["sleep", "99"], cwd=tmp_path, timeout=60)
    answers.append(RunResult(0, "x" * 50, "y" * 5))
    loud = box.run(["yes"], cwd=tmp_path, timeout=60, max_output=10)
    sent = len(host.commands)
    not_started = box.run(["sleep", "99"], cwd=tmp_path, timeout=0)
    assert len(host.commands) == sent
    unlimited = box.run(["python", "x.py"], cwd=tmp_path, timeout=math.inf)

    assert (host_timed_out.returncode, host_timed_out.timed_out) == (None, True)
    assert host_timed_out.stdout == "partial"
    assert (killed_inside.returncode, killed_inside.timed_out) == (None, True)
    assert (died_early.returncode, died_early.timed_out) == (137, False)
    assert (loud.stdout, loud.stderr, loud.truncated) == ("x" * 10, "y" * 5, True)
    assert (not_started.returncode, not_started.timed_out) == (None, True)
    assert unlimited.returncode == 0
    assert host.commands[-1][-3:] == [CONTAINER_ID, "python", "x.py"]
    assert host.timeouts[-1] == math.inf


def test_o9_b08_container_network_off_is_sent_once_and_a_failure_blocks_every_run(
    tmp_path: Path,
) -> None:
    refuse = [True]
    failure = RunResult(1, "", "Error: container is not connected to network bridge")

    def script(line: list[str]) -> RunResult | None:
        if line[1] == "network":
            time.sleep(0.05)
            return failure if refuse[0] else None
        return None

    host = Host(script)
    box = ContainerSandbox("docker", IMAGE, [tmp_path], exec_host=host)
    assert box.run(["pip", "install", "x"], cwd=tmp_path, timeout=60).returncode == 0
    assert not any("--network" in part or part == "none" for line in host.commands for part in line)

    with pytest.raises(SandboxError):
        box.network_off()
    with pytest.raises(SandboxError):
        box.run(["python", "-m", "pytest"], cwd=tmp_path, timeout=60)
    with pytest.raises(SandboxError):
        box.network_off()  # a failed cut is tried again, not remembered as done
    assert host.verbs() == ["run", "exec", "network", "network"]

    refuse[0] = False
    threads = [threading.Thread(target=box.network_off) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    box.network_off()
    assert box.run(["python", "-m", "pytest"], cwd=tmp_path, timeout=60).returncode == 0

    assert host.verbs() == ["run", "exec", "network", "network", "network", "exec"]
    assert host.commands[4] == ["docker", "network", "disconnect", "bridge", CONTAINER_ID]
    timed_out = Host(_fail_verb("network", RunResult(None, "", "", timed_out=True)))
    with pytest.raises(SandboxError):
        ContainerSandbox("docker", IMAGE, [tmp_path], exec_host=timed_out).network_off()


def test_o9_b08_container_close_removes_the_container_once_and_never_raises(
    tmp_path: Path,
) -> None:
    host = Host()
    box = ContainerSandbox("docker", IMAGE, [tmp_path], exec_host=host)

    box.close()
    box.close()

    assert host.commands[1:] == [["docker", "rm", "-f", CONTAINER_ID]]
    with pytest.raises(SandboxError):
        box.run(["python", "-m", "pytest"], cwd=tmp_path, timeout=60)
    box.network_off()
    assert host.verbs() == ["run", "rm"]

    def broken(line: list[str]) -> RunResult | None:
        if line[1] == "rm":
            raise OSError("the runtime went away")
        return None

    ContainerSandbox("docker", IMAGE, [tmp_path], exec_host=Host(broken)).close()
    failing = Host(_fail_verb("rm", RunResult(1, "", "Error: no such container")))
    ContainerSandbox("docker", IMAGE, [tmp_path], exec_host=failing).close()
    assert failing.verbs() == ["run", "rm"]


def test_o9_b08_open_sandbox_picks_the_sandbox_from_the_mode(tmp_path: Path) -> None:
    def found(name: str) -> str | None:
        return f"/usr/bin/{name}"

    def only_podman(name: str) -> str | None:
        return "/usr/bin/podman" if name == "podman" else None

    def nothing(name: str) -> str | None:
        return None

    host = Host()
    off = open_sandbox("none", [tmp_path], image=IMAGE, which=found, exec_host=host)
    no_runtime = open_sandbox("auto", [tmp_path], image=IMAGE, which=nothing, exec_host=host)
    no_image = open_sandbox("auto", [tmp_path], which=found, exec_host=host)
    assert isinstance(off, LocalSandbox) and off.kind == "none"
    assert isinstance(no_runtime, LocalSandbox) and isinstance(no_image, LocalSandbox)
    assert host.commands == []

    auto = open_sandbox("auto", [tmp_path], image=IMAGE, which=only_podman, exec_host=host)
    assert isinstance(auto, ContainerSandbox) and auto.kind == "container"
    assert host.commands[-1][:2] == ["podman", "run"] and IMAGE in host.commands[-1]
    asked = open_sandbox("container", [tmp_path], image=IMAGE, which=found, exec_host=host)
    assert isinstance(asked, ContainerSandbox)
    assert host.commands[-1][:2] == ["docker", "run"]
    assert f"{tmp_path}:{tmp_path}" in host.commands[-1]


def test_o9_b08_open_sandbox_never_falls_back_silently(tmp_path: Path) -> None:
    def found(name: str) -> str | None:
        return f"/usr/bin/{name}"

    host = Host()
    with pytest.raises(SandboxError):
        open_sandbox("container", [tmp_path], image=IMAGE, which=lambda name: None, exec_host=host)
    with pytest.raises(SandboxError):
        open_sandbox("container", [tmp_path], which=found, exec_host=host)
    with pytest.raises(SandboxError):
        open_sandbox("container", [tmp_path], image="", which=found, exec_host=host)
    assert host.commands == []

    down = Host(_fail_verb("run", RunResult(1, "", "Cannot connect to the Docker daemon")))
    with pytest.raises(SandboxError):
        open_sandbox("auto", [tmp_path], image=IMAGE, which=found, exec_host=down)
    with pytest.raises(SandboxError):
        open_sandbox("container", [tmp_path], image=IMAGE, which=found, exec_host=down)
    unknown: Any = "docker"
    with pytest.raises(ValueError):
        open_sandbox(unknown, [tmp_path], image=IMAGE, which=found, exec_host=host)
    # The default host runner reports a missing runtime as a sandbox error, not an OSError.
    with pytest.raises(SandboxError):
        ContainerSandbox("patch-evidence-no-such-runtime", IMAGE, [tmp_path])
