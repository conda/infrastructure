"""Test the release feature choices and their shared workflow template."""

from pathlib import Path

import yaml
from jinja2 import Environment

ROOT = Path(__file__).parent.parent
MAPPING = ROOT / "templates/features.yml"


def _choices():
    return yaml.safe_load(MAPPING.read_text(encoding="utf-8"))


def test_release_choices():
    """Expose exactly the cadence and on-demand release choices."""
    assert set(_choices()) == {"cadence_release", "on_demand_release"}


def test_sources_exist():
    """Resolve every source relative to the mapping file's own directory."""
    for files in _choices().values():
        for entry in files:
            assert (ROOT / "templates" / entry["src"]).is_file(), entry


def test_destinations_unique():
    """Never let a single choice write the same destination twice."""
    for name, files in _choices().items():
        dests = [entry["dst"] for entry in files]
        assert len(dests) == len(set(dests)), name


def test_both_choices_render_release_template():
    """Render one shared workflow whose only difference is the trigger."""
    text = (ROOT / "templates/workflows/prepare-release.yml").read_text(
        encoding="utf-8"
    )
    environment = Environment(
        block_start_string="[%",
        block_end_string="%]",
        variable_start_string="[[",
        variable_end_string="]]",
        comment_start_string="[#",
        comment_end_string="#]",
        keep_trailing_newline=True,
    )
    template = environment.from_string(text)
    renders = {}
    for files in _choices().values():
        entry = next(e for e in files if e["src"].endswith("prepare-release.yml"))
        context = entry.get("with", {})
        renders[bool(context.get("on_demand", False))] = template.render(
            repo={"full_name": "conda/example"},
            source={"html_url": "https://github.com/conda/infrastructure"},
            **context,
        )
    cadence, on_demand = renders[False], renders[True]
    assert "workflow_dispatch:" not in cadence
    assert "branches:" in cadence
    assert "version:" not in cadence
    assert "workflow_dispatch:" in on_demand
    assert "version:" in on_demand
    assert "branches:" not in on_demand
