from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from boxit.cli import _print_token_summary, main
from boxit.packager import PackStats, pack_project


class Issue1Tests(unittest.TestCase):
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

    def run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = main(argv)
        return result, stdout.getvalue(), stderr.getvalue()

    def test_top_files_are_ranked_by_processed_tokens(self) -> None:
        sizes = {"a.txt": 400, "b.txt": 100, "c.txt": 300, "d.txt": 200, "e.txt": 500, "f.txt": 600}
        for name, size in sizes.items():
            self.write(name, "x" * size)
        stats = PackStats()

        pack_project(self.source, self.output, stats=stats)

        self.assertEqual(
            stats.top_files,
            [("f.txt", 150), ("e.txt", 125), ("a.txt", 100), ("c.txt", 75), ("d.txt", 50)],
        )

    def test_top_files_use_processed_tokens_and_skip_non_content(self) -> None:
        self.write("plain.txt", "x" * 400)
        self.write(
            "large.json",
            json.dumps([{"padding": "x" * 1000, "i": index} for index in range(700)]),
        )
        self.write("image.bin", b"\x00" * 1000)
        self.write("app.js.map", "source map")
        stats = PackStats()

        pack_project(self.source, self.output, data_mode="schema", stats=stats)

        self.assertEqual(stats.top_files[0], ("plain.txt", 100))
        paths = [path for path, _ in stats.top_files]
        self.assertNotIn("image.bin", paths)
        self.assertNotIn("app.js.map", paths)

    def test_report_flag_and_thresholds(self) -> None:
        stats = PackStats(est_tokens=100, top_files=[("a.txt", 100)])
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            _print_token_summary(stats, report=False)
        self.assertNotIn("Top 5", stdout.getvalue())

        stdout = io.StringIO()
        with redirect_stdout(stdout):
            _print_token_summary(stats, report=True)
        self.assertIn("Top 5", stdout.getvalue())
        self.assertIn("a.txt: ~100 tokens", stdout.getvalue())

        stats.est_tokens = 50_000
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            _print_token_summary(stats, report=False)
        self.assertNotIn("Top 5", stdout.getvalue())

        stats.est_tokens = 50_001
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            _print_token_summary(stats, report=False)
        self.assertIn("Top 5", stdout.getvalue())

    def test_large_bundle_warning(self) -> None:
        stats = PackStats(est_tokens=150_001, top_files=[("a.txt", 150_001)])
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            _print_token_summary(stats, report=False)
        self.assertIn("Top 5", stdout.getvalue())
        self.assertIn("warning:", stderr.getvalue())
        self.assertIn("context windows", stderr.getvalue())

        stats.est_tokens = 150_000
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            _print_token_summary(stats, report=False)
        self.assertEqual(stderr.getvalue(), "")

    def test_report_flag_reaches_cli(self) -> None:
        self.write("note.txt", "hello")
        result, stdout, _ = self.run_cli(
            ["pack", str(self.source), "-o", str(self.output), "--report"]
        )
        self.assertEqual(result, 0)
        self.assertIn("Top 5", stdout)
        self.assertIn("note.txt", stdout)

    def test_report_flag_works_in_auto_mode(self) -> None:
        self.write("note.txt", "hello")
        with patch("boxit.cli.Path.cwd", return_value=self.source):
            result, stdout, _ = self.run_cli(["--report"])
        self.assertEqual(result, 0)
        self.assertIn("Top 5", stdout)
        self.assertIn("note.txt", stdout)

    def test_cli_threshold_uses_processed_total(self) -> None:
        self.write(
            "large.json",
            json.dumps([{"padding": "x" * 1000, "i": index} for index in range(700)]),
        )

        result, stdout, stderr = self.run_cli(
            ["pack", str(self.source), "-o", str(self.output)]
        )

        self.assertEqual(result, 0)
        self.assertNotIn("Top 5", stdout)
        self.assertNotIn("warning:", stderr)

    def test_cli_large_processed_bundle_warns(self) -> None:
        big_source = self.base / "big-project"
        big_source.mkdir()
        (big_source / "big.txt").write_text("x" * 600004, encoding="utf-8")
        output = self.base / "big-out.txt"

        result, stdout, stderr = self.run_cli(
            ["pack", str(big_source), "-o", str(output)]
        )

        self.assertEqual(result, 0)
        self.assertIn("Top 5", stdout)
        self.assertIn("warning:", stderr)
        self.assertIn("context windows", stderr)

    def test_svg_behavior_remains_unchanged(self) -> None:
        self.write("small.svg", "<svg><text>small</text></svg>")
        self.write("large.svg", "<svg>" + "x" * (20 * 1024) + "</svg>")

        pack_project(self.source, self.output)

        for name in ("small.svg", "large.svg"):
            self.assertEqual(self.action(name), "metadata")
            self.assertIsNone(self.content(name))
            self.assertEqual(self.entries()[name].attrib["media_type"], "image/svg+xml")

    def test_new_default_excludes_and_source_maps(self) -> None:
        directories = ("coverage", ".next", ".nuxt", "target", ".mypy_cache", ".ruff_cache", ".tox")
        for directory in directories:
            self.write(f"{directory}/generated.txt", "generated")
        self.write("app.js.map", "source map")
        self.write("normal.txt", "visible")

        pack_project(self.source, self.output)

        for directory in directories:
            self.assertEqual(self.action(f"{directory}/"), "skipped")
        self.assertEqual(self.action("app.js.map"), "skipped")
        self.assertEqual(self.action("normal.txt"), "included")
        exported = self.output.read_text(encoding="utf-8")
        self.assertNotIn("source map", exported)

    def test_map_output_path_is_rejected(self) -> None:
        output = self.source / "app.js.map"
        with self.assertRaises(ValueError):
            pack_project(self.source, output)
        self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
