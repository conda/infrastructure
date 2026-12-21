"""Tests for publish_conda_incubator.py."""

from __future__ import annotations

import pytest

import publish_conda_incubator as pub

SHA = "a" * 40
TAGS = {"0.3.0": SHA, "0.3.0rc1": SHA}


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
