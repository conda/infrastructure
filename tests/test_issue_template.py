"""Test rendering the shared GitHub bug report form."""

from pathlib import Path
from textwrap import dedent, indent

import pytest
import yaml
from jinja2 import DictLoader, Environment

TEMPLATE = Path(__file__).resolve().parents[1] / "templates/issues/bug.yml"
DETAILS = """\
- type: textarea
  id: details
  attributes:
    label: Bug details
    description: |
      First paragraph.

        Keep this indentation.
      Last line.
"""
EXPECTED_DETAILS = {
    "type": "textarea",
    "id": "details",
    "attributes": {
        "label": "Bug details",
        "description": "First paragraph.\n\n  Keep this indentation.\nLast line.\n",
    },
}
INDENTED = indent(DETAILS, "  ")


def render(details):
    """Render the shared template using the template-files action delimiters."""
    stubs = {} if details is None else {"issue_template_details.yml": details}
    environment = Environment(
        loader=DictLoader(stubs),
        block_start_string="[%",
        block_end_string="%]",
        variable_start_string="[[",
        variable_end_string="]]",
        comment_start_string="[#",
        comment_end_string="#]",
        keep_trailing_newline=True,
    )
    environment.filters["dedent"] = dedent
    template = environment.from_string(TEMPLATE.read_text(encoding="utf-8"))
    return yaml.safe_load(
        template.render(
            repo={"full_name": "conda/example"},
            source={"html_url": "https://github.com/conda/infrastructure"},
        )
    )


def test_details_field():
    """Render the optional details field inside the form body."""
    form = render(INDENTED)
    assert form["body"][-2] == EXPECTED_DETAILS
    assert [field["id"] for field in form["body"][-3:]] == [
        "what",
        "details",
        "context",
    ]


@pytest.mark.parametrize(
    "fragment",
    [
        DETAILS,
        "\n# Optional details\n" + DETAILS,
        "\n\n" + INDENTED + "\n\n",
    ],
    ids=["standalone", "leading-comment", "surrounding-newlines"],
)
def test_details_indentation(fragment):
    """Render the same form regardless of the fragment's starting indentation."""
    assert render(fragment) == render(INDENTED)


def test_dedent_normalizes_additional_indentation():
    """Use the action's dedent filter to normalize a deeper fragment."""
    assert render(indent(DETAILS, "    ")) == render(DETAILS)


@pytest.mark.parametrize(
    "fragment",
    [None, "", "\n", "# Optional details\n"],
    ids=["missing", "empty", "newline", "comment-only"],
)
def test_missing_or_empty_details(fragment):
    """Keep the surrounding form fields when the fragment contributes none."""
    form = render(fragment)
    assert [field["id"] for field in form["body"][-2:]] == ["what", "context"]
