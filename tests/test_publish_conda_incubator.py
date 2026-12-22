"""Tests for scripts/publish_conda_incubator.py."""

from __future__ import annotations

import io
import json
import shutil
import tarfile
import urllib.error
import zipfile
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import publish_conda_incubator as pub
import pytest

if TYPE_CHECKING:
    from pathlib import Path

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
    """Only successful same-repo default-branch, tag and release runs qualify."""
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
    "sha, version, tags, expected",
    [
        (SHA, "0.3.0", TAGS, None),
        (SHA, "0.3.0", {"v0.3.0": SHA}, None),
        (SHA, "0.3.0rc1", TAGS, "dev"),
        ("b" * 40, "0.3.1.dev2", TAGS, "dev"),
        # Built before the tag existed: a dev version of a tagged commit.
        (SHA, "0.2.0.post3+gabc", {"0.2.1": SHA}, "dev"),
        # A moving tag that isn't a version.
        (SHA, "0.3.0.post1", {"nightly": SHA}, "dev"),
    ],
)
def test_label_for(sha, version, tags, expected):
    """Only a release version matching a tag at the commit goes to the channel root."""
    assert pub.label_for(sha, version, tags) == expected


def _tar(members: list[tuple[str, bytes]], mode: str) -> bytes:
    """Return a tarball holding the given member names and contents."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        for name, data in members:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            tf.addfile(member, io.BytesIO(data))
    return buf.getvalue()


def _info_tar(index: dict, mode: str) -> bytes:
    """Return a tarball holding info/index.json, written with mode."""
    return _tar([("info/index.json", json.dumps(index).encode())], mode)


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


OWN = ("info/index.json", json.dumps(INDEX).encode())
OTHER = ("info/index.json", json.dumps(INDEX | {"name": "conda"}).encode())
STEM = "conda-auth-0.3.0-py_0"


@pytest.mark.filterwarnings("ignore:Duplicate name")
@pytest.mark.parametrize(
    "filename, zip_members, tar_members",
    [
        # A second info tarball; conda-package-streaming picks the one named
        # after the file.
        (
            f"{STEM}.conda",
            [(f"info-{STEM}.tar.zst", [OWN]), ("info-x.tar.zst", [OTHER])],
            None,
        ),
        # The only info tarball isn't named after the file.
        (f"{STEM}.conda", [("info-x.tar.zst", [OWN])], None),
        # The same zip entry twice; readers disagree on which one counts.
        (
            f"{STEM}.conda",
            [(f"info-{STEM}.tar.zst", [OWN]), (f"info-{STEM}.tar.zst", [OTHER])],
            None,
        ),
        # Two index.json entries.
        (f"{STEM}.tar.bz2", None, [OWN, OTHER]),
        # The same path spelled differently.
        (f"{STEM}.tar.bz2", None, [OWN, ("./info/index.json", OTHER[1])]),
    ],
)
def test_read_index_rejects_ambiguous_packages(
    tmp_path, filename, zip_members, tar_members
):
    """Packages where another reader could see different metadata raise ValueError."""
    path = tmp_path / filename
    if zip_members is None:
        path.write_bytes(_tar(tar_members, "w:bz2"))
    else:
        with zipfile.ZipFile(path, "w") as zf:
            for name, members in zip_members:
                zf.writestr(name, _tar(members, "w:zst"))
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
    assert all(dest in p.parents for p in paths)


def test_packages_in_artifact_keeps_same_named_files_apart(tmp_path):
    """Same-named packages for different platforms are both kept."""
    artifact = make_zip(
        tmp_path / "artifact.zip",
        {"linux-64/foo-1-0.conda": b"linux", "osx-64/foo-1-0.conda": b"osx"},
    )
    dest = tmp_path / "out"
    dest.mkdir()
    paths = pub.packages_in_artifact(artifact, dest)
    assert [p.name for p in paths] == ["foo-1-0.conda", "foo-1-0.conda"]
    assert sorted(p.read_bytes() for p in paths) == [b"linux", b"osx"]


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


NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


def test_artifact_request_keeps_token_off_redirects():
    """The token goes to api.github.com but not to the redirect target."""
    req = pub.artifact_request("https://api.github.com/x/zip", "tok")
    assert req.unredirected_hdrs == {"Authorization": "Bearer tok"}
    assert "Authorization" not in req.headers


def artifact(id, days=1, name="conda-packages", expired=False):
    """Return an artifact created days before NOW."""
    created_at = (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": id, "name": name, "expired": expired, "created_at": created_at}


def test_recent_artifacts_filters(monkeypatch):
    """Only unexpired, recent artifacts with the right name are returned."""
    artifacts = [
        artifact(1),
        artifact(2, name="conda-packages-linux-64"),
        artifact(3, name="coverage"),
        artifact(4, name="conda-packagesx"),
        artifact(5, expired=True),
        artifact(6, days=8),
    ]
    monkeypatch.setattr(
        pub, "pages", lambda url, token: iter([{"artifacts": artifacts}])
    )
    assert [a["id"] for a in pub.recent_artifacts("o/r", "t", NOW)] == [1, 2]


def test_recent_artifacts_stops_at_the_first_old_page(monkeypatch):
    """A partly old page doesn't end the listing, an entirely old one does."""

    def fake_pages(url, token):
        """Yield pages, and fail if one past the old page is asked for."""
        yield {"artifacts": [artifact(1), artifact(2, days=8)]}
        yield {"artifacts": [artifact(3, days=8, name="x"), artifact(4)]}
        yield {"artifacts": [artifact(5, days=8), artifact(6, days=9)]}
        raise AssertionError("asked for a page after an entirely old one")

    monkeypatch.setattr(pub, "pages", fake_pages)
    assert [a["id"] for a in pub.recent_artifacts("o/r", "t", NOW)] == [1, 4]


def test_is_published(monkeypatch):
    """The version is quoted, a 404 means no, and other errors are raised."""
    urls = []

    def fake_urlopen(url, timeout):
        """Record the URL and fail with the next status."""
        urls.append(url)
        raise urllib.error.HTTPError(url, statuses.pop(0), "", None, None)

    statuses = [404, 500]
    monkeypatch.setattr(pub.urllib.request, "urlopen", fake_urlopen)
    index = INDEX | {"version": "0.3.0+g1"}
    assert pub.is_published(index, "f.conda") is False
    assert urls[0].endswith("/conda-incubator/conda-auth/0.3.0%2Bg1/noarch/f.conda")
    with pytest.raises(urllib.error.HTTPError):
        pub.is_published(index, "f.conda")


@pytest.fixture
def fake_io(monkeypatch, tmp_path):
    """Replace network and upload calls with fakes, and return their state."""
    state = {
        "published": False,
        "upload_ok": True,
        "uploads": [],
        "summary": tmp_path / "summary.md",
    }
    good = make_conda(tmp_path, INDEX)
    other = make_conda(tmp_path, INDEX | {"name": "conda"})
    artifact = make_zip(
        tmp_path / "artifact.zip",
        {good.name: good.read_bytes(), other.name: other.read_bytes()},
    )
    runs = {1: run(), 2: run(event="pull_request")}

    def fake_upload(path, label):
        """Record the upload and return the configured result."""
        state["uploads"].append((path.name, label))
        return state["upload_ok"]

    monkeypatch.setenv("GH_TOKEN", "t")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(state["summary"]))
    monkeypatch.setattr(
        pub,
        "installed_repos",
        lambda token: [
            {
                "name": "conda-auth",
                "full_name": "conda-incubator/conda-auth",
                "default_branch": "main",
            }
        ],
    )
    monkeypatch.setattr(pub, "tag_commits", lambda full_name, token: {})
    monkeypatch.setattr(
        pub,
        "recent_artifacts",
        lambda full_name, token, now: [
            {
                "id": i,
                "archive_download_url": f"https://x/{i}",
                "workflow_run": {"id": i},
            }
            for i in runs
        ],
    )
    monkeypatch.setattr(pub, "get_run", lambda full_name, run_id, token: runs[run_id])
    monkeypatch.setattr(
        pub, "download", lambda url, token, dest: shutil.copy(artifact, dest)
    )
    monkeypatch.setattr(pub, "is_published", lambda index, name: state["published"])
    monkeypatch.setattr(pub, "upload", fake_upload)
    return state


def test_main_uploads_qualifying_packages(fake_io):
    """The default-branch package goes to dev; the PR run and wrong name are skipped."""
    assert pub.main() == 0
    assert fake_io["uploads"] == [("conda-auth-0.3.0-py_0.conda", "dev")]
    summary = fake_io["summary"].read_text()
    assert "uploaded" in summary
    assert summary.count("skipped") == 2


def test_main_skips_files_already_present(fake_io):
    """Files already on anaconda.org are reported, not uploaded again."""
    fake_io["published"] = True
    assert pub.main() == 0
    assert fake_io["uploads"] == []
    assert "already present" in fake_io["summary"].read_text()


def test_main_fails_when_an_upload_fails(fake_io):
    """A failed upload makes the run fail."""
    fake_io["upload_ok"] = False
    assert pub.main() == 1


def test_main_carries_on_after_a_bad_artifact(fake_io, monkeypatch):
    """A failing artifact is reported and the repo's next artifact still publishes."""
    good_download = pub.download

    def flaky_download(url, token, dest):
        """Fail for the first artifact only."""
        if url.endswith("/1"):
            raise OSError("410 Gone")
        good_download(url, token, dest)

    monkeypatch.setattr(pub, "download", flaky_download)
    monkeypatch.setattr(pub, "get_run", lambda full_name, run_id, token: run())
    assert pub.main() == 1
    assert fake_io["uploads"] == [("conda-auth-0.3.0-py_0.conda", "dev")]
    summary = fake_io["summary"].read_text()
    assert "artifact 1" in summary
    assert "410 Gone" in summary


@pytest.mark.parametrize("filename", [f"{STEM}.conda", f"{STEM}.tar.bz2"])
def test_read_index_stops_at_the_size_limit(tmp_path, monkeypatch, filename):
    """A small package that unpacks past the limit raises ValueError."""
    monkeypatch.setattr(pub, "MAX_UNPACKED", 100_000)
    path = tmp_path / filename
    members = [OWN, ("info/zeros", bytes(1_000_000))]
    if filename.endswith(".conda"):
        make_zip(path, {f"info-{STEM}.tar.zst": _tar(members, "w:zst")})
    else:
        path.write_bytes(_tar(members, "w:bz2"))
    assert path.stat().st_size < 10_000
    with pytest.raises(ValueError, match="unpacks to more than"):
        pub.read_index(path)


def test_read_index_rejects_a_huge_index(tmp_path, monkeypatch):
    """An oversized index.json is refused before it is parsed."""
    monkeypatch.setattr(pub, "MAX_INDEX", 10)
    with pytest.raises(ValueError, match="index.json is larger than"):
        pub.read_index(make_conda(tmp_path, INDEX))


def test_packages_in_artifact_stops_at_the_size_limit(tmp_path, monkeypatch):
    """An artifact whose packages add up past the limit is refused unwritten."""
    monkeypatch.setattr(pub, "MAX_UNPACKED", 5)
    artifact = make_zip(
        tmp_path / "artifact.zip", {"a-1-0.conda": b"xxx", "b-1-0.conda": b"xxx"}
    )
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(ValueError, match="unpacks to more than"):
        pub.packages_in_artifact(artifact, dest)
    assert list(dest.iterdir()) == []
