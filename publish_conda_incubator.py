#!/usr/bin/env python3
"""Upload conda packages built by conda-incubator repos to anaconda.org."""

from __future__ import annotations

import re
from datetime import timedelta

CHANNEL = "conda-incubator"
ARTIFACT = "conda-packages"
# Artifacts older than this are not looked at again.
WINDOW = timedelta(days=7)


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
