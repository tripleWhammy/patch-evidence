"""Bead B21, the Vouch record of the pull request's author."""

from __future__ import annotations

from pathlib import Path

import pytest

from patch_evidence import vouch
from patch_evidence.vouch import LOCATIONS, MAX_VOUCH_BYTES, VouchStatus
from tests.o9_support import write_files

REALISTIC = """\
# Trusted contributors of octo/calc
github:octocat
Alice-Dev   maintainer since 2024

gitlab:someone
-github:mallory spam pull requests
-eve
"""


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", {}),
        ("\n\n   \n\t\n", {}),
        ("# only a comment\n", {}),
        ("#alice\n   # bob\n", {}),
        ("alice\n", {"alice": "vouched"}),
        ("alice", {"alice": "vouched"}),
        ("  alice  \r\nbob\r\n", {"alice": "vouched", "bob": "vouched"}),
        ("octo-cat\nUser42\n", {"octo-cat": "vouched", "user42": "vouched"}),
        ("github:alice\n", {"alice": "vouched"}),
        ("GitHub:Alice\n", {"alice": "vouched"}),
        ("gitlab:alice\ncodeberg:bob\n:carol\n", {}),
        ("github:a:b\n", {}),
        ("@alice\ngithub:@bob\n", {"alice": "vouched", "bob": "vouched"}),
        ("@github:alice\n@@bob\n", {}),
        ("-mallory\n", {"mallory": "denounced"}),
        ("-github:mallory spam pull requests\n", {"mallory": "denounced"}),
        ("-@Mallory\n", {"mallory": "denounced"}),
        ("- alice\n-\n", {}),
        ("alice trusted since 2024 # by bob\n", {"alice": "vouched"}),
        ("alice\tgithub:bob\n", {"alice": "vouched"}),
        ("alice\n-alice\n", {"alice": "denounced"}),
        ("-alice\nalice\n", {"alice": "denounced"}),
        ("-Alice\nALICE\ngithub:alice\n", {"alice": "denounced"}),
        ("a" * 39 + "\n", {"a" * 39: "vouched"}),
        ("a" * 40 + "\n", {}),
        ("al_ice\nal.ice\nalice!\nálice\nal/ice\n<b>\n", {}),
        ("alice\x00\nbob\n", {"bob": "vouched"}),
        ("\ufeffalice\nbob\n", {"alice": "vouched", "bob": "vouched"}),
        (
            REALISTIC,
            {
                "octocat": "vouched",
                "alice-dev": "vouched",
                "mallory": "denounced",
                "eve": "denounced",
            },
        ),
    ],
)
def test_o9_b21_parse_reads_one_handle_per_line(
    text: str, expected: dict[str, VouchStatus]
) -> None:
    assert vouch.parse(text) == expected


def test_o9_b21_parse_takes_any_text_without_raising() -> None:
    noise = "".join(chr(n) for n in range(1, 0x300)) + "\ud800\n" + "-" * 5_000 + "\n"
    large = "alice\n" * 100_000 + noise + ":" * 50_000 + "\n-bob reason\n" + "x" * 500_000
    assert vouch.parse(large) == {"alice": "vouched", "bob": "denounced"}


@pytest.mark.parametrize(
    ("author", "expected"),
    [
        ("alice", "vouched"),
        ("Alice", "vouched"),
        ("@ALICE", "vouched"),
        ("  alice\n", "vouched"),
        ("mallory", "denounced"),
        ("@Mallory", "denounced"),
        ("bob", "unknown"),
        ("", "unknown"),
        ("@", "unknown"),
        ("@@alice", "unknown"),
        ("github:alice", "unknown"),
        ("alice mallory", "unknown"),
    ],
)
def test_o9_b21_status_of_looks_the_author_up_without_case(
    author: str, expected: VouchStatus
) -> None:
    entries: dict[str, VouchStatus] = {"alice": "vouched", "mallory": "denounced"}
    assert vouch.status_of(entries, author) == expected
    assert entries == {"alice": "vouched", "mallory": "denounced"}
    assert vouch.status_of({}, author) == "unknown"


def test_o9_b21_no_vouch_file_means_not_present(tmp_path: Path) -> None:
    write_files(tmp_path, {"README.md": "octocat\n", "docs/VOUCHED.td": "octocat\n"})
    assert vouch.vouch_record(tmp_path, "octocat") == {"present": False}
    assert vouch.vouch_record(tmp_path, None) == {"present": False}
    assert vouch.vouch_record(tmp_path / "missing", "octocat") == {"present": False}
    assert LOCATIONS == ("VOUCHED.td", ".github/VOUCHED.td")


@pytest.mark.parametrize("location", ["VOUCHED.td", ".github/VOUCHED.td"])
def test_o9_b21_record_gives_the_author_and_the_status(tmp_path: Path, location: str) -> None:
    write_files(tmp_path, {location: REALISTIC})
    assert vouch.vouch_record(tmp_path, "octocat") == {
        "present": True,
        "author": "octocat",
        "status": "vouched",
    }
    assert vouch.vouch_record(tmp_path, "mallory") == {
        "present": True,
        "author": "mallory",
        "status": "denounced",
    }
    assert vouch.vouch_record(tmp_path, "stranger") == {
        "present": True,
        "author": "stranger",
        "status": "unknown",
    }
    assert vouch.vouch_record(tmp_path, "someone")["status"] == "unknown"
    assert (tmp_path / location).read_text(encoding="utf-8") == REALISTIC


def test_o9_b21_record_keeps_the_author_as_given_minus_the_at_sign(tmp_path: Path) -> None:
    write_files(tmp_path, {"VOUCHED.td": "octocat\n"})
    assert vouch.vouch_record(tmp_path, "@OctoCat") == {
        "present": True,
        "author": "OctoCat",
        "status": "vouched",
    }
    assert vouch.vouch_record(tmp_path, " octocat\n")["author"] == "octocat"
    hostile = "<img src=x onerror=alert(1)>"
    assert vouch.vouch_record(tmp_path, hostile) == {
        "present": True,
        "author": hostile,
        "status": "unknown",
    }


@pytest.mark.parametrize("author", [None, "", "   ", "@", " @ "])
def test_o9_b21_record_without_an_author_is_unknown(tmp_path: Path, author: str | None) -> None:
    write_files(tmp_path, {".github/VOUCHED.td": "octocat\n"})
    assert vouch.vouch_record(tmp_path, author) == {"present": True, "status": "unknown"}


def test_o9_b21_record_cuts_a_long_author_to_one_hundred_characters(tmp_path: Path) -> None:
    write_files(tmp_path, {"VOUCHED.td": "a" * 39 + "\n"})
    record = vouch.vouch_record(tmp_path, "a" * 150)
    assert record == {"present": True, "author": "a" * 99 + "…", "status": "unknown"}
    assert vouch.vouch_record(tmp_path, "a" * 100)["author"] == "a" * 100
    assert vouch.vouch_record(tmp_path, "a" * 39)["status"] == "vouched"


def test_o9_b21_root_file_wins_over_the_github_folder(tmp_path: Path) -> None:
    write_files(tmp_path, {"VOUCHED.td": "-octocat\n", ".github/VOUCHED.td": "octocat\nhubot\n"})
    assert vouch.vouch_record(tmp_path, "octocat")["status"] == "denounced"
    assert vouch.vouch_record(tmp_path, "hubot")["status"] == "unknown"


def test_o9_b21_empty_file_is_present_and_knows_nobody(tmp_path: Path) -> None:
    write_files(tmp_path, {"VOUCHED.td": "", ".github/VOUCHED.td": "octocat\n"})
    assert vouch.vouch_record(tmp_path, "octocat") == {
        "present": True,
        "author": "octocat",
        "status": "unknown",
    }


def test_o9_b21_a_symlinked_file_is_never_read(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    tree = tmp_path / "tree"
    write_files(outside, {"list.td": "octocat\n"})
    tree.mkdir()
    (tree / "VOUCHED.td").symlink_to(outside / "list.td")
    assert vouch.vouch_record(tree, "octocat") == {"present": False}
    write_files(tree, {".github/VOUCHED.td": "-octocat\n"})
    assert vouch.vouch_record(tree, "octocat")["status"] == "denounced"


def test_o9_b21_a_symlinked_folder_is_never_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    tree = tmp_path / "tree"
    write_files(outside, {"VOUCHED.td": "octocat\n"})
    tree.mkdir()
    (tree / ".github").symlink_to(outside, target_is_directory=True)
    assert vouch.vouch_record(tree, "octocat") == {"present": False}


def test_o9_b21_a_folder_named_like_the_file_is_passed_over(tmp_path: Path) -> None:
    write_files(tmp_path, {"VOUCHED.td/inner": "octocat\n"})
    assert vouch.vouch_record(tmp_path, "octocat") == {"present": False}
    write_files(tmp_path, {".github/VOUCHED.td": "octocat\n"})
    assert vouch.vouch_record(tmp_path, "octocat")["status"] == "vouched"


def test_o9_b21_an_oversized_file_means_not_present(tmp_path: Path) -> None:
    line = b"octocat\n"
    (tmp_path / "VOUCHED.td").write_bytes(line + b"#" * (MAX_VOUCH_BYTES - len(line)))
    assert vouch.vouch_record(tmp_path, "octocat")["status"] == "vouched"
    (tmp_path / "VOUCHED.td").write_bytes(line + b"#" * (MAX_VOUCH_BYTES - len(line) + 1))
    assert vouch.vouch_record(tmp_path, "octocat") == {"present": False}
    write_files(tmp_path, {".github/VOUCHED.td": "octocat\n"})
    assert vouch.vouch_record(tmp_path, "octocat") == {"present": False}
    assert MAX_VOUCH_BYTES == 1_000_000


def test_o9_b21_bytes_that_are_not_utf8_do_not_stop_the_reading(tmp_path: Path) -> None:
    (tmp_path / "VOUCHED.td").write_bytes(
        b"\xff\xfe\x00\nocto\xffcat\n-mallory \xc3\x28\noctocat\n"
    )
    assert vouch.vouch_record(tmp_path, "octocat")["status"] == "vouched"
    assert vouch.vouch_record(tmp_path, "mallory")["status"] == "denounced"
    assert vouch.vouch_record(tmp_path, "octo\ufffdcat")["status"] == "unknown"
