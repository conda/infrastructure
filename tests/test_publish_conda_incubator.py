"""Tests for publish_conda_incubator.py."""

from __future__ import annotations

import io
import json
import tarfile
import zipfile
from pathlib import Path

import pytest

import publish_conda_incubator as pub

SHA = "a" * 40
TAGS = {"0.3.0": SHA, "0.3.0rc1": SHA}
INDEX = {"name": "conda-auth", "version": "0.3.0", "build": "py_0", "subdir": "noarch"}


def run(**overrides):
    """Return a successful default-branch push run, with overrides."""
    base = {
        "event": "push",
        "conclusion": "success",
        "head_branch": "main",
        "head_sha": SHA,
        "repository": {"id": 1},
        "head_repository": {"id": 1},
    }
    return base | overrides


@pytest.mark.parametrize(
    "overrides, expected",
    [
        ({}, True),
        ({"head_branch": "0.3.0"}, True),
        ({"event": "release", "head_branch": "0.3.0"}, True),
        ({"head_branch": "0.3.0", "head_sha": "b" * 40}, False),
        ({"head_branch": "feature"}, False),
        ({"event": "pull_request"}, False),
        ({"head_repository": {"id": 2}}, False),
        ({"head_repository": None}, False),
        ({"conclusion": None}, False),
        ({"conclusion": "failure"}, False),
    ],
)
def test_qualifies(overrides, expected):
    """Only finished, successful same-repo default-branch, tag and release runs qualify."""
    assert pub.qualifies(run(**overrides), "main", TAGS) is expected


@pytest.mark.parametrize(
    "version, expected",
    [
        ("0.3.0", False),
        ("2024.1", False),
        ("0.2.1.post33+37742f3", False),
        ("0.3.0rc1", True),
        ("1.0.0a1", True),
        ("0.4.0.dev2", True),
        ("0.4.0.dev2+g1234abc", True),
    ],
)
def test_is_prerelease(version, expected):
    """Letters other than "post", before any local part, mark a pre-release."""
    assert pub.is_prerelease(version) is expected


@pytest.mark.parametrize(
    "sha, version, expected",
    [
        (SHA, "0.3.0", None),
        (SHA, "0.3.0rc1", "dev"),
        ("b" * 40, "0.3.1.dev2", "dev"),
    ],
)
def test_label_for(sha, version, expected):
    """Tagged commits go to the channel root unless the version is a pre-release."""
    assert pub.label_for(sha, version, TAGS) == expected


def _info_tar(index: dict, mode: str) -> bytes:
    """Return a tarball holding info/index.json, written with mode."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        data = json.dumps(index).encode()
        member = tarfile.TarInfo("info/index.json")
        member.size = len(data)
        tf.addfile(member, io.BytesIO(data))
    return buf.getvalue()


def make_conda(dest: Path, index: dict) -> Path:
    """Write a minimal .conda package for index into dest."""
    stem = f"{index['name']}-{index['version']}-{index['build']}"
    path = dest / f"{stem}.conda"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("metadata.json", '{"conda_pkg_format_version": 2}')
        zf.writestr(f"info-{stem}.tar.zst", _info_tar(index, "w:zst"))
    return path


def make_tar_bz2(dest: Path, index: dict) -> Path:
    """Write a minimal .tar.bz2 package for index into dest."""
    path = dest / f"{index['name']}-{index['version']}-{index['build']}.tar.bz2"
    path.write_bytes(_info_tar(index, "w:bz2"))
    return path


def make_zip(path: Path, members: dict[str, bytes]) -> Path:
    """Write a zip with the given member names and contents."""
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


@pytest.mark.parametrize("make", [make_conda, make_tar_bz2])
def test_read_index(tmp_path, make):
    """index.json is read from both package formats."""
    assert pub.read_index(make(tmp_path, INDEX)) == INDEX


def test_read_index_rejects_broken_packages(tmp_path):
    """A .conda that isn't a zip, or has no index.json, raises ValueError."""
    broken = tmp_path / "broken-1-0.conda"
    broken.write_bytes(b"not a zip")
    empty = make_zip(tmp_path / "empty-1-0.conda", {"metadata.json": b"{}"})
    for path in (broken, empty):
        with pytest.raises(ValueError):
            pub.read_index(path)


def test_packages_in_artifact_uses_basenames_only(tmp_path):
    """Package members land in dest under their basename and nowhere else."""
    artifact = make_zip(
        tmp_path / "artifact.zip",
        {
            "../evil-1-0.conda": b"x",
            "noarch/ok-1-0.tar.bz2": b"y",
            "notes.txt": b"z",
            "noarch/": b"",
        },
    )
    dest = tmp_path / "out"
    dest.mkdir()
    paths = pub.packages_in_artifact(artifact, dest)
    assert [p.name for p in paths] == ["evil-1-0.conda", "ok-1-0.tar.bz2"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["artifact.zip", "out"]
    assert sorted(p.name for p in dest.iterdir()) == ["evil-1-0.conda", "ok-1-0.tar.bz2"]


@pytest.mark.parametrize(
    "repo, index, filename, ok",
    [
        ("conda-auth", INDEX, "conda-auth-0.3.0-py_0.conda", True),
        ("Conda-Auth", INDEX, "conda-auth-0.3.0-py_0.conda", True),
        ("conda-auth", INDEX | {"name": "conda"}, "conda-0.3.0-py_0.conda", False),
        ("conda-auth", INDEX, "conda-auth-9.9.9-py_0.conda", False),
    ],
)
def test_check_package(tmp_path, repo, index, filename, ok):
    """Only packages named after the repo, with a matching filename, pass."""
    assert (pub.check_package(tmp_path / filename, index, repo) is None) is ok
