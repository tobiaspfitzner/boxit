from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

from pypdf import PdfWriter

from boxit.packager import _infer_json_schema, _is_previous_boxit, pack_project


class PackagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.source = self.base / "project"
        self.source.mkdir()
        self.output = self.base / "boxit.txt"

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write(self, relative: str, content: str | bytes) -> None:
        path = self.source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")

    def content(self, path: str, output: Path | None = None) -> str | None:
        root = ET.parse(output or self.output).getroot()
        for file_element in root.find("files"):
            if file_element.attrib["path"] == path:
                content = file_element.find("content")
                return None if content is None else content.text or ""
        self.fail(f"file not found in output: {path}")

    def action(self, path: str, output: Path | None = None) -> str:
        root = ET.parse(output or self.output).getroot()
        for entry in root.find("manifest"):
            if entry.attrib["path"] == path:
                return entry.attrib["action"]
        self.fail(f"manifest entry not found: {path}")

    def test_mixed_project_is_parseable_and_sanitized(self) -> None:
        self.write("hello.py", 'print("<hi> & bye")')
        self.write(
            "data.json",
            json.dumps([
                {"name": "a", "value": 1, "padding": "x" * 500},
                {"name": "b", "value": 2, "padding": "y" * 500},
            ]),
        )
        self.write(
            "data.csv",
            "name,value\nalice," + "x" * 500 + "\nbob," + "y" * 500 + "\n",
        )
        notebook = {
            "cells": [
                {
                    "cell_type": "code",
                    "execution_count": 3,
                    "source": ["print('hello')"],
                    "outputs": [{"text": "aGVsbG8="}],
                    "attachments": {"image": {"image/png": "aGVsbG8="}},
                }
            ]
        }
        self.write("notebook.ipynb", json.dumps(notebook))
        self.write("image.bin", b"\x00\x01\x02")
        self.write(".env", "SECRET=do-not-export")

        warnings = pack_project(self.source, self.output, sample_size=1)

        root = ET.parse(self.output).getroot()
        self.assertEqual(root.tag, "boxit")
        self.assertEqual(self.action(".env"), "excluded")
        env_entry = next(
            entry for entry in root.find("manifest") if entry.attrib["path"] == ".env"
        )
        self.assertNotIn("sha256", env_entry.attrib)
        self.assertEqual(self.action("image.bin"), "metadata")
        self.assertTrue(any(".env" in warning for warning in warnings))
        exported = self.output.read_text(encoding="utf-8")
        self.assertNotIn("do-not-export", exported)
        self.assertNotIn("aGVsbG8=", exported)
        self.assertEqual(self.content("hello.py"), 'print("<hi> & bye")')

        json_payload = json.loads(self.content("data.json") or "")
        self.assertEqual(json_payload["sampled_items"], 1)
        self.assertEqual(json_payload["total_items"], 2)
        self.assertEqual(json_payload["schema"]["type"], "array")
        csv_payload = json.loads(self.content("data.csv") or "")
        self.assertEqual(csv_payload["total_rows"], 2)
        self.assertEqual(csv_payload["sampled_rows"], 1)

        notebook_payload = json.loads(self.content("notebook.ipynb") or "")
        cell = notebook_payload["cells"][0]
        self.assertEqual(cell["source"], ["print('hello')"])
        for key in ("outputs", "execution_count", "attachments"):
            self.assertNotIn(key, cell)

    def test_json_and_csv_data_modes(self) -> None:
        json_text = json.dumps([
            {"a": 1, "padding": "x" * 500},
            {"a": 2, "padding": "y" * 500},
        ])
        csv_text = "a,b\n1," + "x" * 500 + "\n2," + "y" * 500 + "\n"
        self.write("data.json", json_text)
        self.write("data.csv", csv_text)

        for mode in ("full", "schema", "schema+sample"):
            with self.subTest(mode=mode):
                output = self.base / f"{mode}.txt"
                pack_project(
                    self.source, output, data_mode=mode, sample_size=1
                )
                json_payload = self.content("data.json", output)
                csv_payload = self.content("data.csv", output)
                if mode == "full":
                    self.assertEqual(json_payload, json_text)
                    self.assertEqual(csv_payload, csv_text)
                    continue
                json_data = json.loads(json_payload or "")
                csv_data = json.loads(csv_payload or "")
                self.assertIn("schema", json_data)
                self.assertIn("schema", csv_data)
                if mode == "schema":
                    self.assertNotIn("sample", json_data)
                    self.assertNotIn("sample", csv_data)
                else:
                    self.assertEqual(len(json_data["sample"]), 1)
                    self.assertEqual(len(csv_data["sample"]["rows"]), 1)

    def test_full_text_preserves_crlf_and_bom(self) -> None:
        self.write("data.csv", b"\xef\xbb\xbfa,b\r\n1,x\r\n")

        pack_project(self.source, self.output, data_mode="full")

        exported = self.output.read_bytes()
        self.assertIn(b"\xef\xbb\xbf", exported)
        self.assertIn(b"&#13;\n", exported)
        self.assertEqual(self.content("data.csv"), "\ufeffa,b\r\n1,x\r\n")

    def test_json_array_schema_covers_different_items(self) -> None:
        schema = _infer_json_schema([{"a": 1}, {"b": 2}])
        item_schema = schema["items"]
        self.assertIn("one_of", item_schema)
        properties = {
            key
            for variant in item_schema["one_of"]
            for key in variant["properties"]
        }
        self.assertEqual(properties, {"a", "b"})

    def test_large_csv_field_is_not_rejected(self) -> None:
        value = "x" * 140000
        self.write("large.csv", f"a,b\nsmall,y\n{value},y\n")

        pack_project(self.source, self.output, sample_size=1)

        payload = json.loads(self.content("large.csv") or "")
        self.assertEqual(payload["total_rows"], 2)
        self.assertEqual(payload["sample"]["rows"][0], ["small", "y"])

    @patch("boxit.packager.PdfReader")
    def test_pdf_text_is_extracted(self, reader: Mock) -> None:
        page = Mock()
        page.extract_text.return_value = "Hello from PDF"
        reader.return_value.pages = [page]
        self.write("document.pdf", b"%PDF-test")

        pack_project(self.source, self.output)

        self.assertEqual(self.content("document.pdf"), "Hello from PDF")
        self.assertEqual(self.action("document.pdf"), "included")

    def test_pdf_without_text_gets_an_explicit_error(self) -> None:
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        with (self.source / "blank.pdf").open("wb") as handle:
            writer.write(handle)

        warnings = pack_project(self.source, self.output)

        self.assertEqual(self.action("blank.pdf"), "error")
        self.assertTrue(any("blank.pdf" in warning for warning in warnings))
        self.assertNotIn("%PDF", self.output.read_text(encoding="utf-8"))

    def test_existing_output_inside_source_is_not_overwritten(self) -> None:
        self.write("existing.txt", "original")
        output = self.source / "existing.txt"

        with self.assertRaises(ValueError):
            pack_project(self.source, output)

        self.assertEqual(output.read_text(encoding="utf-8"), "original")

    def test_previous_boxit_can_be_replaced(self) -> None:
        self.write("note.txt", "one")
        output = self.source / "boxit.txt"
        pack_project(self.source, output)

        self.write("note.txt", "two")
        pack_project(self.source, output)
        with self.assertRaises(ValueError):
            pack_project(self.source, output, overwrite="error")

        self.assertEqual(self.content("note.txt", output), "two")

    def test_previous_boxit_prefix_check(self) -> None:
        valid = self.base / "valid.txt"
        valid.write_text(
            '<?xml version="1.0"?>\n <boxit version="2"><manifest/><files/></boxit>',
            encoding="utf-8",
        )
        self.assertTrue(_is_previous_boxit(valid))
        bom = self.base / "bom.txt"
        bom.write_bytes(
            b'\xef\xbb\xbf \n<boxit version="2"><manifest/><files/></boxit>'
        )
        self.assertTrue(_is_previous_boxit(bom))
        for name, content in {
            "plain": "not xml",
            "other-root": "<root/>",
            "empty": "",
        }.items():
            with self.subTest(name=name):
                path = self.base / f"{name}.txt"
                path.write_text(content, encoding="utf-8")
                self.assertFalse(_is_previous_boxit(path))

    def test_previous_bundle_is_skipped_when_output_is_elsewhere(self) -> None:
        self.write("note.txt", "unique-old-bundle-marker")
        first_output = self.source / "boxit.txt"
        pack_project(self.source, first_output)

        other_output = self.base / "other.txt"
        pack_project(self.source, other_output)

        self.assertEqual(self.action("boxit.txt", other_output), "skipped")
        root = ET.parse(other_output).getroot()
        entry = next(
            item for item in root.find("manifest") if item.attrib["path"] == "boxit.txt"
        )
        self.assertEqual(entry.attrib["reason"], "previous boxit bundle excluded")
        self.assertIsNone(self.content("boxit.txt", other_output))
        self.assertEqual(
            other_output.read_text(encoding="utf-8").count("unique-old-bundle-marker"),
            1,
        )

    def test_generated_files_and_directories_are_skipped(self) -> None:
        self.write(".git/config", "git-secret")
        self.write(".venv/lib/file.txt", "venv-content")
        self.write("__pycache__/module.pyc", b"\x00")
        self.write(".DS_Store", b"\x00")
        self.write("note.txt", "visible")

        pack_project(self.source, self.output)

        exported = self.output.read_text(encoding="utf-8")
        self.assertNotIn("git-secret", exported)
        self.assertNotIn("venv-content", exported)
        for path in (".git/", ".venv/", "__pycache__/", ".DS_Store"):
            self.assertEqual(self.action(path), "skipped")


if __name__ == "__main__":
    unittest.main()
