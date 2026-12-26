from __future__ import annotations

import bz2
import gzip
import importlib.util
import io
import tarfile
import tempfile
import unittest
import warnings
from pathlib import Path
from xml.etree import ElementTree as ET

from boxit.ai import AIConfig
from boxit.outline import outline_content
from boxit.packager import pack_project
from boxit.symbols import _python_symbols, render_symbols


class LargeRepoBugfixTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.source = self.base / "project"
        self.source.mkdir()
        self.output = self.base / "out.txt"

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write(self, relative: str, content: str | bytes) -> None:
        path = self.source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")

    def xml_elements(self) -> tuple[dict[str, ET.Element], dict[str, ET.Element]]:
        root = ET.parse(self.output).getroot()
        manifest = {entry.attrib["path"]: entry for entry in root.find("manifest")}
        files = {element.attrib["path"]: element for element in root.find("files")}
        return manifest, files

    def test_compressed_files_are_metadata_and_plain_files_are_processed(self) -> None:
        archive_buffer = io.BytesIO()
        with tarfile.open(fileobj=archive_buffer, mode="w:gz") as archive:
            archived = b"archived prompt"
            info = tarfile.TarInfo("prompt.txt")
            info.size = len(archived)
            archive.addfile(info, io.BytesIO(archived))
        compressed = {
            "fixtures.json.gz": gzip.compress(b'{"items": [1]}'),
            "prompt-source.txt.gz": gzip.compress(b"compressed prompt"),
            "archive.tar.gz": archive_buffer.getvalue(),
            "dump.json.bz2": bz2.compress(b'{"items": [1]}'),
        }
        plain = {
            "normal.json": '{"items": [1, 2]}',
            "normal.txt": "plain text",
        }
        for name, content in {**compressed, **plain}.items():
            self.write(name, content)

        pack_warnings = pack_project(self.source, self.output, data_mode="full")
        manifest, files = self.xml_elements()

        for name in compressed:
            with self.subTest(compressed=name):
                entry = manifest[name]
                self.assertEqual(entry.attrib["action"], "metadata")
                self.assertEqual(entry.attrib["reason"], "binary content omitted")
                self.assertIsNone(files[name].find("content"))
                self.assertIsNotNone(files[name].find("metadata"))
        for name, original in plain.items():
            with self.subTest(plain=name):
                self.assertEqual(manifest[name].attrib["action"], "included")
                content = files[name].find("content")
                self.assertIsNotNone(content)
                self.assertEqual(content.text, original)
        decode_warnings = [
            warning for warning in pack_warnings if "decode" in warning.casefold()
        ]
        self.assertEqual(decode_warnings, [])

    def test_invalid_python_escapes_do_not_emit_syntax_warnings(self) -> None:
        source = (
            r'pattern = "\W+\S+"'
            "\n\n"
            "def normal_function():\n"
            "    return pattern\n"
        )
        path = self.source / "invalid_escapes.py"
        path.write_text(source, encoding="utf-8")
        spec = importlib.util.spec_from_file_location(
            "boxit_large_repo_bench",
            Path(__file__).resolve().parents[1] / "benchmarks" / "bench.py",
        )
        bench = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bench)
        config = AIConfig(symbol_min_tokens=1000, cache=False, workers=1)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", SyntaxWarning)
            outline = outline_content(path, source)
            symbols = _python_symbols(source, path.name, ())
            rendered, _, _, _ = render_symbols(
                path,
                source,
                config,
                (),
                self.base / "cache",
                self.source,
            )
            names = bench._python_names(source)

        syntax_warnings = [
            warning for warning in caught if issubclass(warning.category, SyntaxWarning)
        ]
        self.assertEqual(syntax_warnings, [])
        self.assertIsNotNone(outline)
        self.assertEqual(outline[0], "outline")
        self.assertIn("normal_function", outline[1])
        self.assertIn("normal_function", {symbol.name for symbol in symbols})
        self.assertIn("normal_function", rendered)
        self.assertIn("normal_function", names)

    def test_line_and_paragraph_separators_use_xml_character_references(self) -> None:
        original = "before\u2028middle\u2029after"
        self.write("separators.txt", original)

        pack_project(self.source, self.output, data_mode="full")

        payload = self.output.read_bytes()
        self.assertNotIn(b"\xe2\x80\xa8", payload)
        self.assertNotIn(b"\xe2\x80\xa9", payload)
        self.assertIn(b"&#x2028;", payload)
        self.assertIn(b"&#x2029;", payload)
        _, files = self.xml_elements()
        content = files["separators.txt"].find("content")
        self.assertIsNotNone(content)
        self.assertEqual(content.text, original)


if __name__ == "__main__":
    unittest.main()
