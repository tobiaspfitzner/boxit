from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from boxit.cli import main
from boxit.config import load_config


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.source = self.base / "project"
        self.source.mkdir()
        self.output = self.base / "explicit.txt"

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write(self, relative: str, content: str) -> None:
        path = self.source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = main(argv)
        return result, stdout.getvalue(), stderr.getvalue()

    def content(self, path: str, output: Path) -> str | None:
        root = ET.parse(output).getroot()
        for file_element in root.find("files"):
            if file_element.attrib["path"] == path:
                content = file_element.find("content")
                return None if content is None else content.text or ""
        self.fail(f"file not found: {path}")

    def test_version_flag(self) -> None:
        result, stdout, stderr = self.run_cli(["--version"])
        self.assertEqual(result, 0)
        self.assertEqual(stdout.strip(), "boxit 0.6.0")
        self.assertEqual(stderr, "")

    def test_no_arguments_uses_current_folder_and_config(self) -> None:
        self.write(
            "data.json",
            json.dumps([
                {"a": 1, "padding": "x" * 500},
                {"a": 2, "padding": "y" * 500},
            ]),
        )
        self.write(
            ".boxit/config.toml",
            '[pack]\noutput = "custom.txt"\ndata_mode = "schema"\nsample_size = 1\n',
        )

        with patch("boxit.cli.Path.cwd", return_value=self.source):
            result, stdout, _ = self.run_cli([])

        self.assertEqual(result, 0)
        self.assertIn("Created", stdout)
        self.assertIn("Tokens:", stdout)
        self.assertIn("processed", stdout)
        self.assertIn("original", stdout)
        output = self.source / "custom.txt"
        self.assertTrue(output.exists())
        payload = json.loads(self.content("data.json", output) or "")
        self.assertIn("schema", payload)
        self.assertNotIn("sample", payload)

    def test_explicit_options_override_config(self) -> None:
        self.write("data.json", '[{"a": 1}]')
        self.write(
            ".boxit/config.toml",
            '[pack]\noutput = "custom.txt"\ndata_mode = "schema"\n',
        )

        result, _, _ = self.run_cli(
            [
                "pack",
                str(self.source),
                "-o",
                str(self.output),
                "--data-mode",
                "full",
            ]
        )

        self.assertEqual(result, 0)
        self.assertEqual(self.content("data.json", self.output), '[{"a": 1}]')
        self.assertFalse((self.source / "custom.txt").exists())

    def test_config_output_cannot_escape_project(self) -> None:
        self.write(".boxit/config.toml", '[pack]\noutput = "../outside.txt"\n')

        with self.assertRaises(ValueError):
            load_config(self.source)

    def test_no_gitignore_flag_in_auto_mode(self) -> None:
        self.write(".gitignore", "ignored.txt\n")
        self.write("ignored.txt", "visible without gitignore")

        with patch("boxit.cli.Path.cwd", return_value=self.source):
            result, _, _ = self.run_cli(["--no-gitignore"])

        self.assertEqual(result, 0)
        output = self.source / "boxit.txt"
        self.assertEqual(
            self.content("ignored.txt", output), "visible without gitignore"
        )


if __name__ == "__main__":
    unittest.main()
