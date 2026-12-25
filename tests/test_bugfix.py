from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from boxit.packager import pack_project


class BugfixTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.source = self.base / "project"
        self.source.mkdir()
        self.output = self.base / "out.txt"

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write(self, relative: str, content: str) -> None:
        path = self.source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def entries(self, output: Path | None = None) -> dict[str, ET.Element]:
        root = ET.parse(output or self.output).getroot()
        return {entry.attrib["path"]: entry for entry in root.find("manifest")}

    def action(self, path: str, output: Path | None = None) -> str:
        return self.entries(output)[path].attrib["action"]

    def content(self, path: str, output: Path | None = None) -> str | None:
        root = ET.parse(output or self.output).getroot()
        for file_element in root.find("files"):
            if file_element.attrib["path"] == path:
                content = file_element.find("content")
                return None if content is None else content.text or ""
        self.fail(f"file not found: {path}")

    def test_small_json_and_csv_fall_back_to_original(self) -> None:
        fixtures = {
            "package.json": '{"a": 1}',
            "data.csv": "a,b\n1,2\n",
        }
        for name, original in fixtures.items():
            self.write(name, original)

        for mode in ("schema", "schema+sample"):
            output = self.base / f"{mode}.txt"
            pack_project(self.source, output, data_mode=mode, sample_size=1)
            for name, original in fixtures.items():
                with self.subTest(mode=mode, file=name):
                    entry = self.entries(output)[name]
                    self.assertEqual(entry.attrib["action"], "included")
                    self.assertIn("fallback to full", entry.attrib["reason"])
                    self.assertEqual(self.content(name, output), original)
                    self.assertLessEqual(
                        int(entry.attrib["est_tokens"]),
                        int(entry.attrib["est_tokens_original"]),
                    )

    def test_large_data_keeps_compressed_modes(self) -> None:
        self.write(
            "large.json",
            json.dumps([
                {"a": 1, "padding": "x" * 500},
                {"a": 2, "padding": "y" * 500},
            ]),
        )
        self.write(
            "large.csv",
            "a,b\n1," + "x" * 500 + "\n2," + "y" * 500 + "\n",
        )

        pack_project(self.source, self.output, data_mode="schema+sample", sample_size=1)

        for name in ("large.json", "large.csv"):
            entry = self.entries()[name]
            self.assertEqual(entry.attrib["action"], "sampled")
            self.assertLessEqual(
                int(entry.attrib["est_tokens"]),
                int(entry.attrib["est_tokens_original"]),
            )

    def test_minified_and_vendor_files_are_skipped(self) -> None:
        self.write("app.min.js", "minified js")
        self.write("app.min.css", "minified css")
        self.write("vendor/lib.js", "vendor code")
        self.write("app.js", "normal js")
        self.write("style.css", "normal css")

        pack_project(self.source, self.output)

        self.assertEqual(self.action("app.min.js"), "skipped")
        self.assertEqual(self.action("app.min.css"), "skipped")
        self.assertEqual(self.action("vendor/"), "skipped")
        self.assertEqual(self.action("app.js"), "included")
        self.assertEqual(self.action("style.css"), "included")
        exported = self.output.read_text(encoding="utf-8")
        self.assertNotIn("minified js", exported)
        self.assertNotIn("vendor code", exported)

    def test_typescript_mime_types(self) -> None:
        for extension in (".ts", ".tsx", ".mts", ".cts"):
            self.write(f"file{extension}", "export const x = 1;\n")

        pack_project(self.source, self.output)

        for extension in (".ts", ".tsx", ".mts", ".cts"):
            entry = self.entries()[f"file{extension}"]
            self.assertEqual(entry.attrib["media_type"], "text/typescript")
            self.assertEqual(entry.attrib["action"], "included")

    def test_minified_and_vendor_output_paths_are_rejected(self) -> None:
        for relative in ("app.min.js", "vendor/out.txt"):
            with self.subTest(relative=relative):
                output = self.source / relative
                with self.assertRaises(ValueError):
                    pack_project(self.source, output)
                self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
