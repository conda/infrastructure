"""Test the conda/infrastructure template-files section JSON Schema."""

import json
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

SCHEMA = (
    Path(__file__).parent.parent / ".github/template-files/infrastructure.schema.json"
)
CONFIG = Path(__file__).parent.parent / "templates/config.yml"

VALIDATOR = Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))


def errors(files):
    """Return the validation errors for a `conda/infrastructure` section."""
    return list(VALIDATOR.iter_errors({"conda/infrastructure": files}))


def test_shipped_config_is_valid():
    """The `conda/infrastructure` document of the shipped config is valid."""
    documents = {
        section: document
        for document in yaml.safe_load_all(CONFIG.read_text(encoding="utf-8"))
        for section in document
    }
    # the config is split per section so each document carries its own modeline
    assert set(documents) == {"conda/governance", "conda/infrastructure"}
    assert list(VALIDATOR.iter_errors(documents["conda/infrastructure"])) == []


@pytest.mark.parametrize(
    "files",
    [
        ["path/to/file"],
        [{"src": "path/to/file"}],
        [{"src": "path/to/file", "dst": "path/to/other"}],
        [{"dst": "path/to/remove", "remove": True}],
        [{"src": "a"}, {"dst": "b", "remove": True}, "c"],
    ],
    ids=["string", "src-only", "dst", "remove", "mixed"],
)
def test_file_entries(files):
    """Accept the documented file entry shapes."""
    assert errors(files) == []


@pytest.mark.parametrize(
    "src,context",
    [
        ("templates/workflows/build.yml", {"noarch": True, "osx_64": True}),
        (
            "templates/workflows/build.yml",
            {"linux_64": False, "conda_build_arguments": "--override-channels"},
        ),
        ("templates/workflows/slow-tests.yml", {"epic_number": 12}),
        ("templates/workflows/slow-tests.yml", {"epic_number": "12"}),
        (
            "templates/workflows/slow-tests.yml",
            {"epic_number": 12, "platforms": ["Linux", "macOS"]},
        ),
        ("templates/workflows/prepare-release.yml", {"on_demand": True}),
        ("templates/workflows/prepare-release.yml", {}),
        (
            "templates/dependabot.yml",
            {"github_actions": {"directories": ["/.github/workflows"]}},
        ),
        ("templates/dependabot.yml", {"docs": "pip", "pre_commit": True}),
        (
            "templates/dependabot.yml",
            {"docs": {"package-ecosystem": "conda", "directories": ["/docs/"]}},
        ),
        (
            "templates/releases/RELEASE_ON_DEMAND.md",
            {"placeholder": "YY.MM.MICRO", "tag_triggered_release": True},
        ),
        ("templates/workflows/check-news.yml", {"news_directory": "releases/news"}),
    ],
    ids=[
        "build-noarch",
        "build-arguments",
        "slow-epic-int",
        "slow-epic-str",
        "slow-platforms",
        "prepare-release",
        "prepare-release-empty",
        "dependabot-actions",
        "dependabot-docs-string",
        "dependabot-docs-mapping",
        "release-on-demand",
        "unknown-template",
    ],
)
def test_template_contexts(src, context):
    """Accept the template contexts the shipped templates read."""
    assert errors([{"src": src, "with": context}]) == []


@pytest.mark.parametrize(
    "src,context",
    [
        ("templates/workflows/build.yml", {"noarch": "yes"}),
        ("templates/workflows/build.yml", {"osx_arm64_typo": True}),
        ("templates/workflows/slow-tests.yml", {}),
        (
            "templates/workflows/slow-tests.yml",
            {"epic_number": 1, "platforms": ["BeOS"]},
        ),
        ("templates/workflows/prepare-release.yml", {"on_demand": "true"}),
        ("templates/dependabot.yml", {"docs": "poetry"}),
        ("templates/dependabot.yml", {"github_actions": {"dirs": ["x"]}}),
    ],
    ids=[
        "build-type",
        "build-typo",
        "slow-missing-epic",
        "slow-platform",
        "prepare-type",
        "dependabot-ecosystem",
        "dependabot-key",
    ],
)
def test_invalid_template_contexts(src, context):
    """Reject contexts the shipped templates would not read."""
    assert len(errors([{"src": src, "with": context}])) == 1


@pytest.mark.parametrize(
    "files",
    [
        [{}],
        [{"src": ""}],
        [{"remove": True}],
        [{"dst": "path", "with": {"key": "value"}}],
    ],
    ids=[
        "empty-entry",
        "empty-src",
        "remove-without-dst",
        "context-without-src",
    ],
)
def test_invalid_entries(files):
    """Reject entries the action cannot process."""
    assert errors(files) != []
