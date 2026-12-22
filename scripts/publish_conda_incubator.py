#!/usr/bin/env python3
"""Upload conda packages built by conda-incubator repos to anaconda.org."""

from __future__ import annotations

import bz2
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import IO, TYPE_CHECKING, Any
from urllib.parse import quote

from compression import zstd

if TYPE_CHECKING:
    from collections.abc import Iterator

CHANNEL = "conda-incubator"
# The artifact name, optionally followed by "-" and anything else.
ARTIFACT = "conda-packages"
# Artifacts older than this are not looked at again.
WINDOW = timedelta(days=7)
EXTENSIONS = (".conda", ".tar.bz2")
# Limits on what one artifact or package may unpack to, so that a
# decompression bomb can't use up the job's disk, memory or time.
MAX_UNPACKED = 1024**3
MAX_INDEX = 1024**2
GITHUB_API = "https://api.github.com"
ANACONDA_API = "https://api.anaconda.org"
GITHUB_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}


def qualifies(run: dict, default_branch: str, tags: dict[str, str]) -> bool:
    """Whether a successful same-repo run built the default branch or a tag."""
    head_repository = run.get("head_repository") or {}
    if run.get("conclusion") != "success":
        return False
    if head_repository.get("id") != run["repository"]["id"]:
        return False
    if run["event"] == "push" and run["head_branch"] == default_branch:
        return True
    return (
        run["event"] in ("push", "release")
        and tags.get(run["head_branch"]) == run["head_sha"]
    )


def is_prerelease(version: str) -> bool:
    """Whether a version has letters other than "post" before any local part."""
    public = version.split("+", 1)[0].lower().replace("post", "")
    return re.search(r"[a-z]", public) is not None


def label_for(head_sha: str, version: str, tags: dict[str, str]) -> str | None:
    """Return the label to upload to, or None for the channel root."""
    # The version must be the tag: a build made before the tag existed has
    # a dev version, and a moving tag like "nightly" names no version.
    released = {tag.removeprefix("v") for tag, sha in tags.items() if sha == head_sha}
    if version in released and not is_prerelease(version):
        return None
    return "dev"


def packages_in_artifact(zip_path: Path, dest: Path) -> list[Path]:
    """Copy the package files in an artifact zip into dest, by basename only."""
    paths = []
    with zipfile.ZipFile(zip_path) as zf:
        # zipfile never reads more of a member than its declared size.
        if sum(member.file_size for member in zf.infolist()) > MAX_UNPACKED:
            raise ValueError(f"artifact unpacks to more than {MAX_UNPACKED} bytes")
        for i, member in enumerate(zf.infolist()):
            # The artifact is untrusted: never use its directory parts.
            name = PurePosixPath(member.filename).name
            if member.is_dir() or not name.endswith(EXTENSIONS):
                continue
            # One folder per member: builds for different subdirs share names.
            path = dest / str(i) / name
            path.parent.mkdir()
            with zf.open(member) as src, path.open("wb") as out:
                shutil.copyfileobj(src, out)
            paths.append(path)
    return paths


class _LimitedReader:
    """Read a decompressed stream, but no more than MAX_UNPACKED bytes of it."""

    def __init__(self, raw: IO[bytes]) -> None:
        self.raw = raw
        self.left = MAX_UNPACKED

    def read(self, size: int) -> bytes:
        """Return up to size bytes, or raise once the limit is passed."""
        data = self.raw.read(size)
        self.left -= len(data)
        if self.left < 0:
            raise ValueError(f"unpacks to more than {MAX_UNPACKED} bytes")
        return data


def _index_from_tar(raw: IO[bytes]) -> dict:
    """Return the one info/index.json in a decompressed tar stream."""
    found = []
    with tarfile.open(fileobj=_LimitedReader(raw), mode="r|") as tf:
        # Read every entry: a second index.json, under any spelling of the
        # path, could be the one anaconda-client publishes from.
        for member in tf:
            if posixpath.normpath(member.name).lstrip("/") != "info/index.json":
                continue
            if member.size > MAX_INDEX:
                raise ValueError(f"index.json is larger than {MAX_INDEX} bytes")
            found.append(json.load(tf.extractfile(member)))
    if len(found) != 1 or not isinstance(found[0], dict):
        raise ValueError(f"expected one info/index.json, found {len(found)}")
    return found[0]


def read_index(path: Path) -> dict:
    """Return info/index.json from a .conda or .tar.bz2 package."""
    try:
        if path.name.endswith(".conda"):
            with zipfile.ZipFile(path) as zf:
                names = zf.namelist()
                if len(names) != len(set(names)):
                    raise ValueError("duplicate zip entries")
                # conda-package-streaming reads info-<filename stem>.tar.zst;
                # accept that one and nothing else.
                info = f"info-{path.name.removesuffix('.conda')}.tar.zst"
                if [name for name in names if name.startswith("info-")] != [info]:
                    raise ValueError(f"expected exactly one info tarball, {info}")
                with zf.open(info) as packed, zstd.open(packed) as raw:
                    return _index_from_tar(raw)
        with bz2.open(path) as raw:
            return _index_from_tar(raw)
    except Exception as exc:
        # One bad file must not stop the run; the caller skips it.
        raise ValueError(
            f"can't read info/index.json from {path.name}: {exc!r}"
        ) from exc


def check_package(path: Path, index: dict, repo_name: str) -> str | None:
    """Return why a package can't be published from repo_name, or None if it can."""
    name = index.get("name")
    # conda package names are lowercase; repo names may not be.
    if name != repo_name.lower():
        return f"package name {name!r} is not the repo name {repo_name.lower()!r}"
    extension = ".conda" if path.name.endswith(".conda") else ".tar.bz2"
    expected = f"{name}-{index.get('version')}-{index.get('build')}{extension}"
    if path.name != expected:
        return f"filename doesn't match index.json, expected {expected}"
    return None


def artifact_request(url: str, token: str) -> urllib.request.Request:
    """Return a GitHub API request whose token isn't passed on to redirects."""
    req = urllib.request.Request(url, headers=GITHUB_HEADERS)
    # Artifact downloads redirect to blob storage, which rejects the token.
    req.add_unredirected_header("Authorization", f"Bearer {token}")
    return req


def pages(url: str, token: str) -> Iterator[Any]:
    """Yield each JSON page of a GitHub API response, following rel="next"."""
    while url:
        with urllib.request.urlopen(artifact_request(url, token), timeout=60) as resp:
            data = json.load(resp)
            link = resp.headers.get("Link", "")
        yield data
        match = re.search(r'<([^>]+)>;\s*rel="next"', link)
        url = match.group(1) if match else ""


def installed_repos(token: str) -> list[dict]:
    """Return the repos the app is installed on, without archived ones."""
    url = f"{GITHUB_API}/installation/repositories?per_page=100"
    return [
        repo
        for page in pages(url, token)
        for repo in page["repositories"]
        if not repo["archived"]
    ]


def tag_commits(full_name: str, token: str) -> dict[str, str]:
    """Map each of a repo's tags to the commit it points at."""
    url = f"{GITHUB_API}/repos/{full_name}/tags?per_page=100"
    return {
        tag["name"]: tag["commit"]["sha"] for page in pages(url, token) for tag in page
    }


def recent_artifacts(full_name: str, token: str, now: datetime) -> list[dict]:
    """Return a repo's unexpired package artifacts from within WINDOW."""
    # The API can only filter by exact name, so list everything. Pages come
    # roughly newest first: stop at the first one with nothing recent on it.
    url = f"{GITHUB_API}/repos/{full_name}/actions/artifacts?per_page=100"
    found = []
    for page in pages(url, token):
        recent = [
            artifact
            for artifact in page["artifacts"]
            if now - datetime.fromisoformat(artifact["created_at"]) <= WINDOW
        ]
        if not recent:
            break
        found += [
            artifact
            for artifact in recent
            if not artifact["expired"]
            and f"{artifact['name']}-".startswith(f"{ARTIFACT}-")
        ]
    return found


def get_run(full_name: str, run_id: int, token: str) -> dict:
    """Return a workflow run."""
    return next(pages(f"{GITHUB_API}/repos/{full_name}/actions/runs/{run_id}", token))


def download(url: str, token: str, dest: Path) -> None:
    """Download an artifact zip to dest."""
    request = artifact_request(url, token)
    with urllib.request.urlopen(request, timeout=300) as resp, dest.open("wb") as out:
        shutil.copyfileobj(resp, out)


def is_published(index: dict, filename: str) -> bool:
    """Whether a file is already on the channel, under any label."""
    path = f"{index['name']}/{index['version']}/{index.get('subdir')}/{filename}"
    url = f"{ANACONDA_API}/dist/{CHANNEL}/{quote(path)}"
    try:
        with urllib.request.urlopen(url, timeout=60):
            return True
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise


def upload(path: Path, label: str | None) -> bool:
    """Upload one file with anaconda-client; the token comes from ANACONDA_API_TOKEN."""
    args = ["anaconda", "upload", "--user", CHANNEL, "--skip-existing", "--no-progress"]
    if label:
        args += ["--label", label]
    return subprocess.run([*args, str(path)], check=False).returncode == 0


def _publish_file(
    repo: dict, run: dict, path: Path, tags: dict[str, str], rows: list
) -> bool:
    """Check and upload one package file; return False if its upload failed."""
    try:
        index = read_index(path)
    except ValueError as exc:
        rows.append((repo["name"], path.name, "-", f"skipped: {exc}"))
        return True
    reason = check_package(path, index, repo["name"])
    if reason:
        rows.append((repo["name"], path.name, "-", f"skipped: {reason}"))
        return True
    if is_published(index, path.name):
        rows.append((repo["name"], path.name, "-", "already present"))
        return True
    label = label_for(run["head_sha"], str(index["version"]), tags)
    where = label or "channel root"
    ok = upload(path, label)
    rows.append((repo["name"], path.name, where, "uploaded" if ok else "upload failed"))
    return ok


def _publish_artifact(
    repo: dict, artifact: dict, token: str, tags: dict[str, str], rows: list
) -> bool:
    """Publish one artifact if its run qualifies; return False if an upload failed."""
    run = get_run(repo["full_name"], artifact["workflow_run"]["id"], token)
    if not qualifies(run, repo["default_branch"], tags):
        event, branch = run.get("event"), run.get("head_branch")
        why = f"{event} run on {branch}, {run.get('conclusion')}"
        rows.append(
            (repo["name"], f"artifact {artifact['id']}", "-", f"skipped: {why}")
        )
        return True
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        zip_path = Path(tmp, "artifact.zip")
        download(artifact["archive_download_url"], token, zip_path)
        dest = Path(tmp, "packages")
        dest.mkdir()
        for path in packages_in_artifact(zip_path, dest):
            ok &= _publish_file(repo, run, path, tags, rows)
    return ok


def _publish_repo(repo: dict, token: str, now: datetime, rows: list) -> bool:
    """Publish one repo's recent artifacts; return False if anything failed."""
    ok = True
    tags = tag_commits(repo["full_name"], token)
    for artifact in recent_artifacts(repo["full_name"], token, now):
        try:
            ok &= _publish_artifact(repo, artifact, token, tags, rows)
        except Exception as exc:
            # One bad artifact shouldn't hold up the repo's others.
            rows.append(
                (repo["name"], f"artifact {artifact['id']}", "-", f"error: {exc!r}")
            )
            ok = False
    return ok


def _write_summary(rows: list) -> None:
    """Print the results table and add it to the job summary."""
    lines = ["## conda-incubator publisher", ""]
    if rows:
        lines += ["| Repo | File | Label | Result |", "| --- | --- | --- | --- |"]
        lines += [
            "| " + " | ".join(str(cell).replace("|", "\\|") for cell in row) + " |"
            for row in rows
        ]
    else:
        lines.append("Nothing to publish.")
    text = "\n".join(lines) + "\n"
    print(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as out:
            out.write(text)


def main() -> int:
    """Publish qualifying packages from every repo the app is installed on."""
    token = os.environ["GH_TOKEN"]
    now = datetime.now(timezone.utc)
    rows: list[tuple[str, str, str, str]] = []
    ok = True
    for repo in installed_repos(token):
        try:
            ok &= _publish_repo(repo, token, now, rows)
        except Exception as exc:
            # One repo's API error shouldn't hold up the others.
            rows.append((repo["name"], "-", "-", f"error: {exc!r}"))
            ok = False
    _write_summary(rows)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
