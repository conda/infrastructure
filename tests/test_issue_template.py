"""Test rendering the shared GitHub bug report form."""

from pathlib import Path
from textwrap import indent
from unittest import TestCase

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


class TestBugReportTemplate(TestCase):
    """Check that optional issue fields stay inside the form body."""

    def render(self, details):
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
        template = environment.from_string(TEMPLATE.read_text(encoding="utf-8"))
        return yaml.safe_load(
            template.render(
                repo={"full_name": "conda/example"},
                source={"html_url": "https://github.com/conda/infrastructure"},
            )
        )

    def test_details_indentation(self):
        """Render the same form regardless of the fragment's starting indentation."""
        indented = indent(DETAILS, "  ")
        expected = self.render(indented)
        self.assertEqual(expected["body"][-2], EXPECTED_DETAILS)
        self.assertEqual(
            [field["id"] for field in expected["body"][-3:]],
            ["what", "details", "context"],
        )
        for fragment in (
            DETAILS,
            "\n# Optional details\n" + DETAILS,
            "\n# Optional details\n" + indented,
        ):
            with self.subTest(fragment=fragment):
                self.assertEqual(self.render(fragment), expected)

    def test_missing_or_empty_details(self):
        """Keep the surrounding form fields when the fragment contributes none."""
        for fragment in (None, ""):
            with self.subTest(fragment=fragment):
                form = self.render(fragment)
                self.assertEqual(
                    [field["id"] for field in form["body"][-2:]], ["what", "context"]
                )
