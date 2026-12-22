#!/usr/bin/env python3
"""Upload conda packages built by conda-incubator repos to anaconda.org."""

import json
import os
import re
import subprocess
import sys
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple
from urllib.parse import quote

import httpx2
from conda_package_streaming.package_streaming import stream_conda_info

CHANNEL = "conda-incubator"
WINDOW = timedelta(days=7)
# What one artifact or package may unpack to, against decompression bombs.
MAX_UNPACKED = 1024**3


class Row(NamedTuple):
    """A line of the job summary."""

    repo: str
    item: str
    result: str
    failed: bool = False


def pages(github: httpx2.Client, path: str):
    """Yield every page of a GitHub API listing."""
    url = f"{path}?per_page=100"
    while url:
        response = github.get(url).raise_for_status()
        yield response.json()
        url = response.links.get("next", {}).get("url")


def recent_artifacts(github: httpx2.Client, repo: str) -> list[dict]:
    """Return a repo's artifacts named conda-packages or conda-packages-*."""
    found = []
    # The API can't filter by prefix. Pages come roughly newest first, so stop
    # at the first one with nothing recent on it.
    for page in pages(github, f"/repos/{repo}/actions/artifacts"):
        recent = [
            artifact
            for artifact in page["artifacts"]
            if datetime.now(UTC) - datetime.fromisoformat(artifact["created_at"])
            <= WINDOW
        ]
        if not recent:
            break
        found += [
            artifact
            for artifact in recent
            if not artifact["expired"]
            and re.fullmatch(r"conda-packages(-.*)?", artifact["name"])
        ]
    return found


def qualifies(run: dict, default_branch: str, tags: dict[str, str]) -> bool:
    """Whether a successful same-repo run built the default branch or a tag."""
    return (
        run["conclusion"] == "success"
        and run["event"] in ("push", "release")
        and (run["head_repository"] or {}).get("id") == run["repository"]["id"]
        and (
            run["head_branch"] == default_branch
            or tags.get(run["head_branch"]) == run["head_sha"]
        )
    )


def label_for(head_sha: str, version: str, tags: dict[str, str]) -> str:
    """Return "main", the channel root, for a tagged release and "dev" otherwise."""
    # A build made before its tag existed has a dev version, and a moving tag
    # like "nightly" names no version, so compare the version with the tag.
    released = {tag.removeprefix("v") for tag, sha in tags.items() if sha == head_sha}
    public = version.lower().partition("+")[0].replace("post", "")
    prerelease = re.search("[a-z]", public)
    return "main" if version in released and not prerelease else "dev"


def unpack(archive: Path, dest: Path) -> list[Path]:
    """Extract an artifact's packages, each into its own folder."""
    with zipfile.ZipFile(archive) as zf:
        members = [
            member
            for member in zf.infolist()
            if member.filename.endswith((".conda", ".tar.bz2"))
        ]
        if sum(member.file_size for member in members) > MAX_UNPACKED:
            raise ValueError(f"artifact unpacks to more than {MAX_UNPACKED} bytes")
        return [Path(zf.extract(m, dest / str(i))) for i, m in enumerate(members)]


def read_index(path: Path, repo: str) -> dict:
    """Return a package's index.json, or raise if repo may not publish it."""
    index = None
    # This is the reader anaconda-client uses, and it takes the first index.json.
    for tar, member in stream_conda_info(str(path)):
        # The position in the tarball counts the headers too.
        if member.offset_data + member.size > MAX_UNPACKED:
            raise ValueError(f"unpacks to more than {MAX_UNPACKED} bytes")
        if member.name == "info/index.json" and index is None:
            index = json.loads(tar.extractfile(member).read(1024**2))
    if index is None:
        raise ValueError("no info/index.json")
    if index["name"] != repo.lower():
        raise ValueError(f"{index['name']} is not named after the repo")
    stem = f"{index['name']}-{index['version']}-{index['build']}"
    if path.name not in (f"{stem}.conda", f"{stem}.tar.bz2"):
        raise ValueError(f"filename doesn't match index.json, which says {stem}")
    return index


def publish_package(path: Path, repo: str, head_sha: str, tags: dict) -> Row:
    """Upload one package unless it's refused or already on the channel."""
    try:
        index = read_index(path, repo)
    except Exception as exc:
        return Row(repo, path.name, f"skipped: {exc!r}")
    file = quote(f"{repo.lower()}/{index['version']}/{index['subdir']}/{path.name}")
    response = httpx2.get(f"https://api.anaconda.org/dist/{CHANNEL}/{file}", timeout=60)
    if response.status_code != 404:
        response.raise_for_status()
        return Row(repo, path.name, "already present")
    label = label_for(head_sha, index["version"], tags)
    command = ["anaconda", "upload", "--user", CHANNEL, "--label", label]
    command += ["--skip-existing", "--no-progress", str(path)]
    if subprocess.run(command, check=False).returncode:
        return Row(repo, path.name, "upload failed", failed=True)
    return Row(repo, path.name, f"uploaded to {label}")


def publish_repo(github: httpx2.Client, repo: dict):
    """Publish a repo's recent artifacts, yielding a row for each result."""
    name, full_name = repo["name"], repo["full_name"]
    tags = {
        tag["name"]: tag["commit"]["sha"]
        for page in pages(github, f"/repos/{full_name}/tags")
        for tag in page
    }
    for artifact in recent_artifacts(github, full_name):
        item = f"{artifact['name']} ({artifact['id']})"
        # One bad artifact shouldn't hold up the others.
        try:
            url = f"/repos/{full_name}/actions/runs/{artifact['workflow_run']['id']}"
            run = github.get(url).raise_for_status().json()
            if not qualifies(run, repo["default_branch"], tags):
                why = f"{run['event']} on {run['head_branch']}, {run['conclusion']}"
                yield Row(name, item, f"skipped: {why}")
                continue
            with TemporaryDirectory() as tmp:
                archive = Path(tmp, "artifact.zip")
                url = artifact["archive_download_url"]
                with (
                    github.stream("GET", url) as response,
                    archive.open("wb") as file,
                ):
                    response.raise_for_status()
                    file.writelines(response.iter_bytes())
                for path in unpack(archive, Path(tmp)):
                    yield publish_package(path, name, run["head_sha"], tags)
        except Exception as exc:
            yield Row(name, item, f"error: {exc!r}", failed=True)


def main() -> int:
    """Publish from every repo the app is installed on and write the summary."""
    github = httpx2.Client(
        base_url="https://api.github.com",
        headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}"},
        # Artifacts redirect to a storage host, which doesn't get the token.
        follow_redirects=True,
        timeout=60,
    )
    rows = []
    for page in pages(github, "/installation/repositories"):
        for repo in page["repositories"]:
            try:
                rows += publish_repo(github, repo)
            except Exception as exc:
                rows.append(Row(repo["name"], "-", f"error: {exc!r}", failed=True))
    lines = ["| Repo | Item | Result |", "| --- | --- | --- |"]
    # Names come from the artifacts: keep each row on one line, in its cells.
    lines += [
        f"| {' | '.join(re.sub(r'[|\s]+', ' ', cell) for cell in row[:3])} |"
        for row in rows
    ]
    summary = "\n".join(lines) if rows else "Nothing to publish."
    print(summary)
    with open(os.environ.get("GITHUB_STEP_SUMMARY", os.devnull), "a") as file:
        print(summary, file=file)
    return int(any(row.failed for row in rows))


if __name__ == "__main__":
    sys.exit(main())
