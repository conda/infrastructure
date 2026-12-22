"""Tests for scripts/publish_conda_incubator.py."""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
import zipfile
from datetime import datetime, timedelta, timezone

import publish_conda_incubator as pub
import pytest
import requests

SHA = "a" * 40
TAGS = {"0.3.0": SHA, "0.3.0rc1": SHA}
INDEX = {"name": "my-package", "version": "0.3.0", "build": "0", "subdir": "linux-64"}
STEM = "my-package-0.3.0-0"
OWN = ("info/index.json", json.dumps(INDEX).encode())
OTHER = ("info/index.json", json.dumps(INDEX | {"name": "conda"}).encode())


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
    "version, tag, expected",
    [
        ("0.3.0", "0.3.0", "main"),
        ("0.3.0", "v0.3.0", "main"),
        ("2024.1", "2024.1", "main"),
        ("0.3.0.post1", "0.3.0.post1", "main"),
        ("0.3.0+abc", "0.3.0+abc", "main"),
        ("0.3.0rc1", "0.3.0rc1", "dev"),
        ("1.0.0A1", "1.0.0A1", "dev"),
        ("0.4.0.dev2", "0.4.0.dev2", "dev"),
        # Built before the tag existed: a dev version of a tagged commit.
        ("0.2.0.post3+gabc", "0.2.1", "dev"),
        # A moving tag that isn't a version.
        ("0.3.0.post1", "nightly", "dev"),
    ],
)
def test_label_for(version, tag, expected):
    """Only a release version matching a tag at the commit goes to the channel root."""
    assert pub.label_for(SHA, version, {tag: SHA}) == expected
    assert pub.label_for("b" * 40, version, {tag: SHA}) == "dev"


def tar(members, mode):
    """Return a tarball holding the given (name, content) pairs."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        for name, data in members:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            tf.addfile(member, io.BytesIO(data))
    return buf.getvalue()


def make_zip(*members):
    """Return a zip holding the given (name, content) pairs."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members:
            zf.writestr(name, data)
    return buf.getvalue()


def conda(*members, stem=STEM):
    """Return a .conda package whose info tarball has the given members."""
    return make_zip((f"info-{stem}.tar.zst", tar(members, "w:zst")))


@pytest.mark.parametrize(
    "filename, content",
    [
        (f"{STEM}.conda", conda(OWN)),
        (f"{STEM}.tar.bz2", tar([OWN], "w:bz2")),
        # anaconda-client reads the first one, so that's the one that counts.
        (f"{STEM}.conda", conda(OWN, OTHER)),
        (f"{STEM}.conda", conda(("./info/index.json", OTHER[1]), OWN)),
    ],
)
def test_read_index(tmp_path, filename, content):
    """index.json is read from both formats, whatever the case of the repo name."""
    path = tmp_path / filename
    path.write_bytes(content)
    assert pub.read_index(path, "My-Package") == INDEX


@pytest.mark.parametrize(
    "filename, content",
    [
        (f"{STEM}.conda", b"not a zip"),
        (f"{STEM}.conda", make_zip(("metadata.json", b"{}"))),
        (f"{STEM}.conda", conda(("info/about.json", b"{}"))),
        (f"{STEM}.conda", conda(("./info/index.json", OWN[1]))),
        # Another package's metadata, on its own or ahead of the right one.
        (f"{STEM}.conda", conda(OTHER)),
        (f"{STEM}.conda", conda(OTHER, OWN)),
        (f"{STEM}.tar.bz2", tar([OTHER, OWN], "w:bz2")),
        ("conda-0.3.0-0.conda", conda(OTHER, stem="conda-0.3.0-0")),
        # An info tarball that isn't the file's own, or two that could be.
        (f"{STEM}.conda", conda(OWN, stem="x")),
        (
            f"{STEM}.conda",
            make_zip(
                (f"info-{STEM}.tar.zst", tar([OWN], "w:zst")),
                (f"info-{STEM}x.tar.zst", tar([OTHER], "w:zst")),
            ),
        ),
        # A filename that index.json doesn't agree with.
        ("my-package-9.9.9-0.conda", conda(OWN, stem="my-package-9.9.9-0")),
    ],
)
def test_read_index_refuses(tmp_path, filename, content):
    """Broken, ambiguous and other projects' packages are refused."""
    path = tmp_path / filename
    path.write_bytes(content)
    with pytest.raises(Exception):  # noqa: B017
        pub.read_index(path, "my-package")


def test_size_limits(tmp_path, monkeypatch):
    """Packages and artifacts that unpack past the limit are refused."""
    monkeypatch.setattr(pub, "MAX_UNPACKED", 100_000)
    zeros = bytes(1_000_000)
    path = tmp_path / f"{STEM}.conda"
    path.write_bytes(conda(OWN, ("info/zeros", zeros)))
    with pytest.raises(ValueError, match="unpacks to more than"):
        pub.read_index(path, "my-package")
    path.write_bytes(conda(OWN, *[(f"info/{i}", b"") for i in range(300)]))
    with pytest.raises(ValueError, match="unpacks to more than"):
        pub.read_index(path, "my-package")
    path.write_bytes(make_zip(("a-1-0.conda", zeros)))
    with pytest.raises(ValueError, match="unpacks to more than"):
        pub.unpack(path, tmp_path / "out")


def test_unpack(tmp_path):
    """Packages stay inside dest, and same-named ones don't overwrite each other."""
    archive = tmp_path / "artifact.zip"
    archive.write_bytes(
        make_zip(
            ("../evil-1-0.conda", b"evil"),
            ("linux-64/foo-1-0.conda", b"linux"),
            ("osx-64/foo-1-0.conda", b"osx"),
            ("notes.txt", b""),
        )
    )
    dest = tmp_path / "out"
    paths = pub.unpack(archive, dest)
    assert [path.read_bytes() for path in paths] == [b"evil", b"linux", b"osx"]
    assert all(path.resolve().is_relative_to(dest.resolve()) for path in paths)


class Web(requests.adapters.BaseAdapter):
    """Answers requests from a dict of URL to body, status or redirect target."""

    def __init__(self):
        """Start with nothing to answer."""
        super().__init__()
        self.answers, self.requests = {}, []

    def send(self, request, **kwargs):
        """Return the answer for a URL, or a 404."""
        self.requests.append(request)
        answer = self.answers.get(request.url.partition("?")[0], 404)
        response = requests.Response()
        response.request, response.url = request, request.url
        response.status_code = answer if isinstance(answer, int) else 200
        response.raw = io.BytesIO()
        if isinstance(answer, str):
            response.status_code = 302
            response.headers["Location"] = answer
        elif isinstance(answer, bytes):
            response.raw = io.BytesIO(answer)
        elif not isinstance(answer, int):
            response.raw = io.BytesIO(json.dumps(answer).encode())
        return response


def artifact(id, days=1, name="conda-packages", expired=False):
    """Return an artifact of run id, created that many days ago."""
    created_at = datetime.now(timezone.utc) - timedelta(days=days)
    return {
        "id": id,
        "name": name,
        "expired": expired,
        "created_at": created_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "workflow_run": {"id": id},
        "archive_download_url": f"{pub.GITHUB}/zip/{id}",
    }


REPO = f"{pub.GITHUB}/repos/conda-incubator/my-package"
DIST = f"https://api.anaconda.org/dist/{pub.CHANNEL}/my-package"


@pytest.fixture
def web(monkeypatch, tmp_path):
    """Fake GitHub, anaconda.org and the upload command for one installed repo."""
    web = Web()
    package = (f"{STEM}.conda", conda(OWN))
    web.uploads, web.upload_status = [], 0
    web.answers = {
        f"{pub.GITHUB}/installation/repositories": {
            "repositories": [
                {
                    "name": "my-package",
                    "full_name": "conda-incubator/my-package",
                    "default_branch": "main",
                }
            ]
        },
        f"{REPO}/tags": [{"name": "0.3.0", "commit": {"sha": SHA}}],
        f"{REPO}/actions/artifacts": {"artifacts": [artifact(1)]},
        f"{REPO}/actions/runs/1": run(),
        f"{REPO}/actions/runs/2": run(),
        f"{pub.GITHUB}/zip/1": "https://blob.example/1",
        f"{pub.GITHUB}/zip/2": "https://blob.example/1",
        "https://blob.example/1": make_zip(package),
    }

    def upload(command, check):
        """Record an upload."""
        web.uploads.append(command)
        return subprocess.CompletedProcess(command, web.upload_status)

    monkeypatch.setattr(requests.Session, "get_adapter", lambda self, url: web)
    monkeypatch.setattr(pub.subprocess, "run", upload)
    monkeypatch.setenv("GH_TOKEN", "secret")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    web.summary = tmp_path / "summary.md"
    return web


def test_main_uploads(web):
    """A tagged release goes to the channel root, without forcing anything."""
    assert pub.main() == 0
    [command] = web.uploads
    assert command[:-1] == [
        *("anaconda", "upload", "--user", "conda-incubator", "--label", "main"),
        *("--skip-existing", "--no-progress"),
    ]
    assert command[-1].endswith(f"/{STEM}.conda")
    assert "uploaded to main" in web.summary.read_text()


def test_main_keeps_the_token_on_github(web):
    """Neither the artifact storage nor anaconda.org gets the GitHub token."""
    pub.main()
    got_token = {
        request.url.split("/")[2]: "Authorization" in request.headers
        for request in web.requests
    }
    assert got_token == {
        "api.github.com": True,
        "blob.example": False,
        "api.anaconda.org": False,
    }


def test_main_skips(web):
    """Pull request runs, refused packages and existing files aren't uploaded."""
    web.answers[f"{REPO}/actions/artifacts"] = {"artifacts": [artifact(1), artifact(2)]}
    web.answers[f"{REPO}/actions/runs/2"] = run(event="pull_request")
    version = INDEX | {"version": "0.3.0+g1"}
    web.answers["https://blob.example/1"] = make_zip(
        ("bad|\n::warning::-1-0.conda", b""),
        (
            "my-package-0.3.0+g1-0.conda",
            conda((OWN[0], json.dumps(version).encode()), stem="my-package-0.3.0+g1-0"),
        ),
    )
    web.answers[f"{DIST}/0.3.0%2Bg1/linux-64/my-package-0.3.0%2Bg1-0.conda"] = {}
    assert pub.main() == 0
    assert web.uploads == []
    summary = web.summary.read_text()
    assert summary.count("skipped") == 2
    assert "already present" in summary
    assert all(line.startswith("| ") for line in summary.splitlines())


def test_main_reports_failures_and_carries_on(web):
    """A bad artifact or a failed upload fails the run, but the rest still publish."""
    web.answers[f"{REPO}/actions/artifacts"] = {"artifacts": [artifact(1), artifact(2)]}
    web.answers[f"{pub.GITHUB}/zip/1"] = 410
    assert pub.main() == 1
    assert len(web.uploads) == 1
    assert "410" in web.summary.read_text()
    web.answers[f"{pub.GITHUB}/zip/1"] = "https://blob.example/1"
    web.upload_status = 1
    assert pub.main() == 1
    assert "upload failed" in web.summary.read_text()


def test_main_carries_on_after_a_bad_repo(web):
    """One repo's API error doesn't stop the next repo."""
    [good] = web.answers[f"{pub.GITHUB}/installation/repositories"]["repositories"]
    bad = good | {"name": "bad", "full_name": "conda-incubator/bad"}
    web.answers[f"{pub.GITHUB}/installation/repositories"] = {
        "repositories": [bad, good]
    }
    assert pub.main() == 1
    assert len(web.uploads) == 1


def test_recent_artifacts(monkeypatch):
    """Names and dates are filtered, and paging ends at the first all-old page."""

    def pages(github, path):
        """Yield pages, and fail if one past the old page is asked for."""
        yield {
            "artifacts": [
                artifact(1),
                artifact(2, name="conda-packages-linux-64"),
                artifact(3, name="coverage"),
                artifact(4, name="conda-packagesx"),
                artifact(5, expired=True),
                artifact(6, days=8),
            ]
        }
        yield {"artifacts": [artifact(7, days=8), artifact(8)]}
        yield {"artifacts": [artifact(9, days=8)]}
        raise AssertionError("asked for a page after an entirely old one")

    monkeypatch.setattr(pub, "pages", pages)
    assert [a["id"] for a in pub.recent_artifacts(None, "o/r")] == [1, 2, 8]
