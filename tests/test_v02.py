from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from boxit.config import load_config
from boxit.packager import PackStats, _infer_json_schema, pack_project


class V02Tests(unittest.TestCase):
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

    def entries(self) -> dict[str, ET.Element]:
        root = ET.parse(self.output).getroot()
        return {entry.attrib["path"]: entry for entry in root.find("manifest")}

    def action(self, path: str) -> str:
        return self.entries()[path].attrib["action"]

    def content(self, path: str, output: Path | None = None) -> str | None:
        root = ET.parse(output or self.output).getroot()
        for file_element in root.find("files"):
            if file_element.attrib["path"] == path:
                content = file_element.find("content")
                return None if content is None else content.text or ""
        self.fail(f"file not found: {path}")

    def test_hard_excludes_and_legacy_files(self) -> None:
        self.write("uv.lock", "lock")
        self.write("package-lock.json", "lock")
        self.write("node_modules/pkg/index.js", "module")
        self.write("dist/app.js", "bundle")
        self.write("build/out.txt", "build")
        self.write(".pytest_cache/state", "cache")
        self.write(".bundle/config.toml", "legacy")
        self.write("bundle.txt", "legacy export")
        self.write("note.txt", "visible")

        pack_project(self.source, self.output)

        for path in (
            "uv.lock",
            "package-lock.json",
            "node_modules/",
            "dist/",
            "build/",
            ".pytest_cache/",
            ".bundle/",
            "bundle.txt",
        ):
            self.assertEqual(self.action(path), "skipped")
        self.assertEqual(self.action("note.txt"), "included")
        exported = self.output.read_text(encoding="utf-8")
        self.assertNotIn("legacy export", exported)
        self.assertEqual((self.source / "bundle.txt").read_text(), "legacy export")

    def test_gitignore_negation_and_config_exclude(self) -> None:
        self.write(".gitignore", "ignored.txt\ntemp/\n!temp/keep.txt\n")
        self.write(
            ".boxit/config.toml", '[pack]\nexclude = ["config-only.txt"]\n'
        )
        self.write("ignored.txt", "ignored")
        self.write("temp/drop.txt", "drop")
        self.write("temp/keep.txt", "keep")
        self.write("config-only.txt", "config excluded")
        self.write("visible.txt", "visible")
        config = load_config(self.source)

        pack_project(self.source, self.output, exclude=config.exclude)

        self.assertEqual(self.action("ignored.txt"), "skipped")
        self.assertEqual(self.action("temp/drop.txt"), "skipped")
        self.assertEqual(self.action("temp/keep.txt"), "included")
        self.assertEqual(self.action("config-only.txt"), "skipped")
        self.assertEqual(self.action("visible.txt"), "included")

    def test_gitignore_prunes_unrelated_directory_with_negation(self) -> None:
        self.write(".gitignore", ".pixi/*\n!.pixi/config.toml\n.bench/\n")
        self.write(".pixi/config.toml", "keep")
        self.write(".pixi/other.toml", "drop")
        for index in range(14):
            self.write(f".bench/file{index:02}.txt", "drop")

        pack_project(self.source, self.output)

        self.assertEqual(self.action(".pixi/config.toml"), "included")
        self.assertEqual(self.action(".pixi/other.toml"), "skipped")
        manifest = ET.parse(self.output).getroot().find("manifest")
        bench_entries = [
            entry
            for entry in manifest
            if entry.attrib["path"].startswith(".bench/")
        ]
        self.assertEqual(
            [entry.attrib["path"] for entry in bench_entries], [".bench/"]
        )
        self.assertEqual(bench_entries[0].attrib["action"], "skipped")

    def test_gitignore_wildcard_negation_prunes_unrelated_subdirectory(self) -> None:
        self.write(".gitignore", "temp/\n!temp/keep*.txt\n")
        self.write("temp/keep-one.txt", "keep")
        self.write("temp/drop.txt", "drop")
        self.write("temp/nested/keep.txt", "nested")

        pack_project(self.source, self.output)

        self.assertEqual(self.action("temp/keep-one.txt"), "included")
        self.assertEqual(self.action("temp/drop.txt"), "skipped")
        self.assertEqual(self.action("temp/nested/"), "skipped")
        self.assertNotIn("temp/nested/keep.txt", self.entries())

    def test_gitignore_double_star_negation_reaches_nested_files(self) -> None:
        self.write(".gitignore", "temp/\n!temp/**/keep.txt\n")
        self.write("temp/keep.txt", "keep")
        self.write("temp/drop.txt", "drop")
        self.write("temp/nested/keep.txt", "keep")
        self.write("temp/nested/drop.txt", "drop")
        self.write("temp/nested/deeper/keep.txt", "keep")

        pack_project(self.source, self.output)

        for path in (
            "temp/keep.txt",
            "temp/nested/keep.txt",
            "temp/nested/deeper/keep.txt",
        ):
            self.assertEqual(self.action(path), "included")
        for path in ("temp/drop.txt", "temp/nested/drop.txt"):
            self.assertEqual(self.action(path), "skipped")

    def test_gitignore_unanchored_negation_keeps_matching_descendants(self) -> None:
        self.write(".gitignore", ".bench/\n!keep.txt\n")
        self.write(".bench/keep.txt", "keep")
        self.write(".bench/drop.txt", "drop")

        pack_project(self.source, self.output)

        self.assertEqual(self.action(".bench/keep.txt"), "included")
        self.assertEqual(self.action(".bench/drop.txt"), "skipped")
        self.assertNotIn(".bench/", self.entries())

    def test_no_gitignore_keeps_config_excludes(self) -> None:
        self.write(".gitignore", "ignored.txt\n")
        self.write("ignored.txt", "visible")
        self.write("config-only.txt", "excluded")

        pack_project(
            self.source,
            self.output,
            use_gitignore=False,
            exclude=("config-only.txt",),
        )

        self.assertEqual(self.action("ignored.txt"), "included")
        self.assertEqual(self.action("config-only.txt"), "skipped")

    def test_manifest_newlines_tokens_and_content_preservation(self) -> None:
        content = "first\n<entry> & more\nlast"
        self.write("note.txt", content)
        self.write("other.txt", "xy")
        stats = PackStats()

        pack_project(self.source, self.output, stats=stats)

        exported = self.output.read_text(encoding="utf-8")
        manifest = exported.split("<manifest>", 1)[1].split("</manifest>", 1)[0]
        self.assertIn("\n  <entry", manifest)
        self.assertIn("/>\n  <entry", manifest.replace(" />", "/>"))
        self.assertEqual(self.content("note.txt"), content)
        entry = self.entries()["note.txt"]
        expected = (len(content) + 3) // 4
        self.assertEqual(entry.attrib["est_tokens"], str(expected))
        self.assertEqual(entry.attrib["est_tokens_original"], str(expected))
        self.assertEqual(stats.est_tokens, expected + 1)
        self.assertEqual(stats.est_tokens_original, expected + 1)

    def test_array_schema_is_capped(self) -> None:
        values = [{f"key_{index}": index} for index in range(101)]
        schema = _infer_json_schema(values)
        self.assertEqual(schema["length"], 101)
        self.assertTrue(schema["schema_truncated"])
        self.assertEqual(schema["items_inspected"], 100)
        self.assertEqual(len(schema["items"]["one_of"]), 100)
        self.assertNotIn("key_100", json.dumps(schema))

    def test_hard_excluded_output_is_rejected(self) -> None:
        for relative in ("bundle.txt", ".bundle/config.toml", "dist/out.txt", "uv.lock"):
            with self.subTest(relative=relative):
                output = self.source / relative
                with self.assertRaises(ValueError):
                    pack_project(self.source, output)
                self.assertFalse(output.exists())

    def test_regular_file_with_excluded_directory_name_is_skipped(self) -> None:
        self.write(".git", "gitdir: /tmp/worktree")

        pack_project(self.source, self.output)

        self.assertEqual(self.action(".git"), "skipped")
        self.assertNotIn("gitdir:", self.output.read_text(encoding="utf-8"))

    def test_malformed_previous_export_is_not_overwritten(self) -> None:
        output = self.source / "boxit.txt"
        malformed = '<boxit version="2"><manifest><entry></boxit>'
        output.write_text(malformed, encoding="utf-8")

        with self.assertRaises(ValueError):
            pack_project(self.source, output)

        self.assertEqual(output.read_text(encoding="utf-8"), malformed)

    def test_bom_gitignore_and_lone_cr(self) -> None:
        self.write(".gitignore", b"\xef\xbb\xbfignored.txt\n")
        self.write("ignored.txt", "ignored")
        self.write("cr.txt", b"a\rb")

        pack_project(self.source, self.output, data_mode="full")

        self.assertEqual(self.action("ignored.txt"), "skipped")
        self.assertEqual(self.content("cr.txt"), "a\rb")

    def test_array_schema_boundary_and_nested_truncation(self) -> None:
        exact_schema = _infer_json_schema([{"a": i} for i in range(100)])
        self.assertNotIn("schema_truncated", exact_schema)

        nested_schema = _infer_json_schema([[{"key": i} for i in range(101)]])
        self.assertTrue(nested_schema["items"]["schema_truncated"])
        self.assertEqual(nested_schema["items"]["items_inspected"], 100)


if __name__ == "__main__":
    unittest.main()
