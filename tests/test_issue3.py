from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from boxit.budget import matches_focus, parse_budget, parse_focus
from boxit.cli import main
from boxit.config import load_config
from boxit.packager import FileResult, PackStats, _apply_budget, pack_project


class Issue3Tests(unittest.TestCase):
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

    def test_budget_and_focus_parsing(self) -> None:
        self.assertEqual(parse_budget("120k"), 120000)
        self.assertEqual(parse_budget("150000"), 150000)
        self.assertEqual(parse_budget("100K"), 100000)
        self.assertEqual(parse_budget("100k"), 100000)
        self.assertEqual(parse_budget(0), 0)
        self.assertIsNone(parse_budget(None))
        for value in ("-1", "1.5k", "k", "1kk", True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_budget(value)

        self.assertEqual(parse_focus("export, chart,,export"), ("export", "chart"))
        self.assertEqual(parse_focus(["Export", "chart"]), ("export", "chart"))
        self.assertEqual(parse_focus(""), ())
        self.assertEqual(parse_focus(iter(["export"])), ("export",))
        self.assertEqual(parse_focus({"export"}), ("export",))
        self.assertTrue(matches_focus("src/Export/file.ts", ("export",)))
        self.assertFalse(matches_focus("src/other/file.ts", ("export",)))

    def test_config_and_cli_budget_focus_override(self) -> None:
        self.write(
            ".boxit/config.toml",
            '[pack]\nbudget = "100k"\nfocus = ["export"]\n',
        )
        config = load_config(self.source)
        self.assertEqual(config.budget, 100000)
        self.assertEqual(config.focus, ("export",))

        captured = {}

        def fake_pack(*args, **kwargs):
            captured.update(kwargs)
            stats = kwargs["stats"]
            stats.est_tokens = 0
            stats.est_tokens_original = 0
            stats.top_files = []
            return []

        with patch("boxit.cli.pack_project", side_effect=fake_pack):
            result, _, _ = self.run_cli(
                [
                    "pack",
                    str(self.source),
                    "-o",
                    str(self.output),
                    "--budget",
                    "0",
                    "--focus",
                    "",
                ]
            )
        self.assertEqual(result, 0)
        self.assertEqual(captured["budget"], 0)
        self.assertEqual(captured["focus"], ())

    def make_results(self) -> list[FileResult]:
        def result(path: str, tokens: int) -> FileResult:
            return FileResult(
                path,
                "text/plain",
                content="x" * (tokens * 4),
                action="included",
                est_tokens=tokens,
                est_tokens_original=tokens,
            )

        return [
            result("README.md", 100),
            result("src/export.ts", 300),
            result("tests/big.py", 200),
            result("src/big.py", 150),
            result("src/other.js", 100),
            result("data.json", 100),
        ]

    def fake_outline(self, path: str, text: str):
        if Path(path).suffix in {".py", ".js", ".ts"}:
            return "outline", "x", "mock outline"
        return None

    def test_budget_stages_and_focus_priority(self) -> None:
        with patch("boxit.packager.outline_content", side_effect=self.fake_outline):
            results, warnings = _apply_budget(self.make_results(), [], 550, ("export",))

        self.assertEqual(warnings, [])
        self.assertLessEqual(sum(r.est_tokens for r in results if r.content is not None), 550)
        self.assertEqual(self.action_from(results, "tests/big.py"), "outline")
        self.assertEqual(self.action_from(results, "src/big.py"), "outline")
        self.assertEqual(self.action_from(results, "src/other.js"), "outline")
        self.assertEqual(self.action_from(results, "data.json"), "included")
        self.assertEqual(self.action_from(results, "README.md"), "included")
        self.assertEqual(self.action_from(results, "src/export.ts"), "included")

    def test_budget_stage_three_and_impossible_warning(self) -> None:
        with patch("boxit.packager.outline_content", side_effect=self.fake_outline):
            results, warnings = _apply_budget(self.make_results(), [], 450, ("export",))
            self.assertLessEqual(sum(r.est_tokens for r in results if r.content is not None), 450)
            self.assertEqual(self.action_from(results, "data.json"), "metadata")
            self.assertEqual(self.action_from(results, "src/other.js"), "outline")

            results, warnings = _apply_budget(self.make_results(), [], 50, ("export",))

        self.assertTrue(any("budget limit could not be reached" in warning for warning in warnings))
        self.assertGreater(sum(r.est_tokens for r in results if r.content is not None), 50)
        self.assertEqual(self.action_from(results, "README.md"), "included")
        self.assertEqual(self.action_from(results, "src/export.ts"), "included")

    def action_from(self, results: list[FileResult], path: str) -> str:
        return next(result for result in results if result.path == path).action

    def test_focus_without_budget_forces_full_and_outlines_others(self) -> None:
        focused_source = "export function focused() {\n  console.log('body');\n}\n"
        other_python = "def other() -> int:\n    result = 1 + 2 + 3 + 4 + 5\n    print(result)\n    return result\n"
        other_js = "export function other() {\n  console.log('one');\n  console.log('two');\n}\n"
        self.write("src/export.ts", focused_source)
        self.write("src/other.py", other_python)
        self.write("src/other.js", other_js)
        self.write("README.md", "# Readme\n")

        pack_project(
            self.source,
            self.output,
            code_mode="outline",
            focus=iter(["export"]),
            budget=None,
        )

        self.assertEqual(self.action("src/export.ts"), "included")
        self.assertEqual(self.content("src/export.ts"), focused_source)
        self.assertEqual(self.action("src/other.py"), "outline")
        self.assertEqual(self.action("src/other.js"), "outline")
        self.assertEqual(self.action("README.md"), "included")

    def test_stage_one_outline_failure_becomes_metadata(self) -> None:
        with patch("boxit.packager.outline_content", return_value=None):
            results, warnings = _apply_budget(self.make_results(), [], 550, ("export",))

        self.assertEqual(warnings, [])
        self.assertEqual(self.action_from(results, "tests/big.py"), "metadata")
        entry = next(result for result in results if result.path == "tests/big.py")
        self.assertEqual(entry.reason, "budget limit")
        self.assertIsNone(entry.content)
        self.assertLessEqual(sum(r.est_tokens for r in results if r.content is not None), 550)

    def test_budget_processing_handles_many_files(self) -> None:
        results = [FileResult("README.md", "text/plain", content="x" * 400, action="included", est_tokens=100, est_tokens_original=100)]
        results.extend(
            FileResult(
                f"src/file{index}.py",
                "text/x-python",
                content="x" * 40,
                action="included",
                est_tokens=10,
                est_tokens_original=10,
            )
            for index in range(500)
        )
        with patch("boxit.packager.outline_content", side_effect=self.fake_outline):
            results, warnings = _apply_budget(results, [], 0, ())

        self.assertTrue(any("budget limit could not be reached" in warning for warning in warnings))
        self.assertEqual(sum(r.est_tokens for r in results if r.content is not None), 100)
        self.assertTrue(all(result.action == "metadata" for result in results[1:]))

    def test_zero_budget_warns_and_keeps_manifest_consistent(self) -> None:
        self.write("src/export.ts", "export const value = 1;\n")
        self.write("src/other.py", "def other() -> int:\n    result = 1 + 2 + 3\n    return result\n")
        self.write("data.json", '{"a": 1}')
        self.write("README.md", "# Readme\n")
        stats = PackStats()

        warnings = pack_project(
            self.source,
            self.output,
            budget=0,
            focus=("export",),
            stats=stats,
        )

        self.assertTrue(any("budget limit could not be reached" in warning for warning in warnings))
        entries = self.entries()
        manifest_total = sum(int(entry.attrib["est_tokens"]) for entry in entries.values())
        self.assertEqual(stats.est_tokens, manifest_total)
        self.assertGreater(stats.est_tokens, 0)
        self.assertEqual(self.action("data.json"), "metadata")
        self.assertEqual(entries["data.json"].attrib["reason"], "budget limit")
        self.assertEqual(self.action("src/export.ts"), "included")

    def test_budget_end_to_end_outline_and_metadata(self) -> None:
        (self.source / "tests").mkdir()
        (self.source / "src").mkdir()
        self.write("README.md", "readme " * 50)
        self.write("src/export.ts", "export function focused() {\n  console.log(\"body\");\n}\n")
        self.write("tests/big.py", "def big() -> int:\n    result = 1 + 2 + 3 + 4 + 5\n    print(result)\n    return result\n")
        self.write("src/big.py", "def big() -> int:\n    result = 1 + 2 + 3 + 4 + 5 + 6 + 7 + 8\n    print(result)\n    return result\n")
        self.write("src/other.js", "export function other() {\n  console.log(\"one\");\n  console.log(\"two\");\n  console.log(\"three\");\n}\n")
        self.write("data.json", '{"padding": "' + "x" * 400 + '"}')
        stats = PackStats()

        warnings = pack_project(
            self.source,
            self.output,
            budget=200,
            focus=("export",),
            stats=stats,
        )

        self.assertEqual(warnings, [])
        self.assertLessEqual(stats.est_tokens, 200)
        self.assertEqual(self.action("tests/big.py"), "outline")
        self.assertEqual(self.action("src/big.py"), "outline")
        self.assertEqual(self.action("src/other.js"), "outline")
        self.assertEqual(self.action("data.json"), "metadata")
        self.assertEqual(self.entries()["data.json"].attrib["reason"], "budget limit")
        self.assertEqual(self.action("src/export.ts"), "included")
        self.assertEqual(self.action("README.md"), "included")

    def test_default_without_budget_or_focus_is_unchanged(self) -> None:
        source = "def example() -> int:\n    result = 1 + 2 + 3\n    return result\n"
        self.write("example.py", source)

        pack_project(self.source, self.output)

        self.assertEqual(self.action("example.py"), "included")
        self.assertEqual(self.content("example.py"), source)


if __name__ == "__main__":
    unittest.main()
