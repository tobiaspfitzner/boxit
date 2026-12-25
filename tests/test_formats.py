from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

import pyarrow as pa
import pyarrow.parquet as pq
from docx import Document
from openpyxl import Workbook

from boxit.packager import pack_project


class FormatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.source = self.base / "project"
        self.source.mkdir()
        self.output = self.base / "out.txt"

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def content(self, path: str, output: Path | None = None) -> str | None:
        root = ET.parse(output or self.output).getroot()
        for file_element in root.find("files"):
            if file_element.attrib["path"] == path:
                content = file_element.find("content")
                return None if content is None else content.text or ""
        self.fail(f"file not found: {path}")

    def action(self, path: str) -> str:
        root = ET.parse(self.output).getroot()
        for entry in root.find("manifest"):
            if entry.attrib["path"] == path:
                return entry.attrib["action"]
        self.fail(f"manifest entry not found: {path}")

    def test_xlsx_sheets_use_table_modes(self) -> None:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Sheet1"
        sheet.append(["name", "value"])
        sheet.append(["a", 1])
        sheet.append(["b", 2])
        workbook.save(self.source / "book.xlsx")
        workbook.close()

        pack_project(self.source, self.output, sample_size=1)

        payload = json.loads(self.content("book.xlsx") or "")
        sheet_payload = payload["sheets"][0]
        self.assertEqual(sheet_payload["name"], "Sheet1")
        data = sheet_payload["data"]
        self.assertEqual(data["total_rows"], 2)
        self.assertEqual(data["sampled_rows"], 1)
        self.assertEqual(data["sample"]["rows"], [["a", 1]])
        self.assertEqual(data["schema"]["columns"][1]["type"], "integer")

        full_output = self.base / "full.txt"
        pack_project(self.source, full_output, data_mode="full")
        full_payload = json.loads(self.content("book.xlsx", full_output) or "")
        self.assertEqual(len(full_payload["sheets"][0]["data"]["rows"]), 2)

    def test_docx_extracts_paragraphs_and_tables(self) -> None:
        document = Document()
        document.add_paragraph("Hello DOCX")
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "left"
        table.cell(0, 1).text = "right"
        document.save(self.source / "document.docx")

        pack_project(self.source, self.output)

        content = self.content("document.docx") or ""
        self.assertIn("Hello DOCX", content)
        self.assertIn("left\tright", content)

    def test_parquet_schema_sample_and_full(self) -> None:
        table = pa.Table.from_pylist(
            [{"name": "a", "value": 1}, {"name": "b", "value": 2}]
        )
        pq.write_table(table, self.source / "data.parquet")

        pack_project(self.source, self.output, sample_size=1)

        payload = json.loads(self.content("data.parquet") or "")
        self.assertEqual(payload["total_rows"], 2)
        self.assertEqual(payload["sampled_rows"], 1)
        self.assertEqual(payload["sample"]["rows"], [["a", 1]])
        self.assertIn("name: string", payload["arrow_schema"])
        self.assertIn("value: int64", payload["arrow_schema"])

        schema_output = self.base / "schema.txt"
        pack_project(self.source, schema_output, data_mode="schema")
        schema_payload = json.loads(self.content("data.parquet", schema_output) or "")
        self.assertNotIn("sample", schema_payload)
        self.assertEqual(schema_payload["schema"]["row_count"], 2)

        full_output = self.base / "full.txt"
        pack_project(self.source, full_output, data_mode="full")
        full_payload = json.loads(self.content("data.parquet", full_output) or "")
        self.assertEqual(len(full_payload["rows"]), 2)

    def test_invalid_office_file_gets_error_placeholder(self) -> None:
        (self.source / "bad.docx").write_bytes(b"not a docx")

        pack_project(self.source, self.output)

        self.assertEqual(self.action("bad.docx"), "error")
        self.assertNotIn("not a docx", self.output.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
