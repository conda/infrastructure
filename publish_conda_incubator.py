#!/usr/bin/env python3
"""Upload conda packages built by conda-incubator repos to anaconda.org."""

from __future__ import annotations

import json
import re
import shutil
import tarfile
import zipfile
from datetime import timedelta
from pathlib import Path, PurePosixPath

CHANNEL = "conda-incubator"
ARTIFACT = "conda-packages"
# Artifacts older than this are not looked at again.
WINDOW = timedelta(days=7)
EXTENSIONS = (".conda", ".tar.bz2")


def qualifies(run: dict, default_branch: str, tags: dict[str, str]) -> bool:
    """Whether a successful same-repo run built the default branch or a tag at its commit."""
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
    if head_sha in tags.values() and not is_prerelease(version):
        return None
    return "dev"


def packages_in_artifact(zip_path: Path, dest: Path) -> list[Path]:
    """Copy the package files in an artifact zip into dest, by basename only."""
    paths = []
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            # The artifact is untrusted: never use its directory parts.
            name = PurePosixPath(member.filename).name
            if member.is_dir() or not name.endswith(EXTENSIONS):
                continue
            path = dest / name
            with zf.open(member) as src, path.open("wb") as out:
                shutil.copyfileobj(src, out)
            paths.append(path)
    return sorted(paths)


def _index_from_tar(tf: tarfile.TarFile) -> dict:
    """Return info/index.json from a tarball opened in stream mode."""
    for member in tf:
        if member.name == "info/index.json":
            index = json.load(tf.extractfile(member))
            if isinstance(index, dict):
                return index
            break
    raise ValueError("no usable info/index.json")


def read_index(path: Path) -> dict:
    """Return info/index.json from a .conda or .tar.bz2 package."""
    try:
        if path.name.endswith(".conda"):
            with zipfile.ZipFile(path) as zf:
                info = next(
                    name
                    for name in zf.namelist()
                    if name.startswith("info-") and name.endswith(".tar.zst")
                )
                with zf.open(info) as raw, tarfile.open(fileobj=raw, mode="r|zst") as tf:
                    return _index_from_tar(tf)
        with tarfile.open(path, mode="r|bz2") as tf:
            return _index_from_tar(tf)
    except Exception as exc:
        # One bad file must not stop the run; the caller skips it.
        raise ValueError(f"can't read info/index.json from {path.name}: {exc!r}") from exc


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
