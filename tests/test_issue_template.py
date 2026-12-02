"""Test rendering the shared GitHub bug report form."""

from pathlib import Path
from textwrap import dedent, indent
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

    def render(self, details, *, dedent_filter=True):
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
        if dedent_filter:
            environment.filters["dedent"] = dedent
        template = environment.from_string(TEMPLATE.read_text(encoding="utf-8"))
        return yaml.safe_load(
            template.render(
                repo={"full_name": "conda/example"},
                source={"html_url": "https://github.com/conda/infrastructure"},
            )
        )

    def test_details_indentation(self):
        """Render both fragment styles with and without the dedent filter."""
        indented = indent(DETAILS, "  ")
        expected = self.render(indented)
        self.assertEqual(expected["body"][-2], EXPECTED_DETAILS)
        self.assertEqual(
            [field["id"] for field in expected["body"][-3:]],
            ["what", "details", "context"],
        )
        for dedent_filter in (False, True):
            for fragment in (
                DETAILS,
                indented,
                "\n# Optional details\n" + DETAILS,
                "\n# Optional details\n" + indented,
                DETAILS + "# End of details\n",
                indented + "# End of details\n",
            ):
                with self.subTest(dedent_filter=dedent_filter, fragment=fragment):
                    self.assertEqual(
                        self.render(fragment, dedent_filter=dedent_filter), expected
                    )

    def test_dedent_normalizes_additional_indentation(self):
        """Use the action's dedent filter to normalize a deeper fragment."""
        self.assertEqual(self.render(indent(DETAILS, "    ")), self.render(DETAILS))

    def test_missing_or_empty_details(self):
        """Keep the surrounding form fields when the fragment contributes none."""
        for dedent_filter in (False, True):
            for fragment in (None, "", "\n", "# Optional details\n"):
                with self.subTest(dedent_filter=dedent_filter, fragment=fragment):
                    form = self.render(fragment, dedent_filter=dedent_filter)
                    self.assertEqual(
                        [field["id"] for field in form["body"][-2:]],
                        ["what", "context"],
                    )
