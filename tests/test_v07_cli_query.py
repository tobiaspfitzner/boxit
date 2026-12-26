from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

import boxit.packager as packager
from boxit.cli import main


@contextmanager
def _case_insensitive_filesystem():
    """Force alias handling on case-sensitive test runners."""
    with (
        patch(
            "boxit.packager._filesystem_case_insensitive",
            return_value=True,
            create=True,
        ),
        patch(
            "boxit.query._filesystem_case_insensitive",
            return_value=True,
            create=True,
        ),
    ):
        yield


class V07CliQueryTests(unittest.TestCase):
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

    def run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                result = main(argv)
            except SystemExit as exc:
                result = exc.code if isinstance(exc.code, int) else 1
        return result, stdout.getvalue(), stderr.getvalue()

    def read_json(self, argv: list[str]) -> dict:
        result, stdout, stderr = self.run_cli(argv)
        self.assertEqual(result, 0, stderr)
        return json.loads(stdout)

    def assert_read_rejected(
        self,
        target: str,
        fragment: str,
        *extra: str,
        root: Path | None = None,
    ) -> None:
        root_path = self.source if root is None else root
        result, stdout, stderr = self.run_cli(
            ["read", target, "--root", str(root_path), "--json", *extra]
        )
        self.assertEqual(result, 1)
        self.assertEqual(stdout, "")
        self.assertIn(fragment, stderr)
        self.assertNotIn("Traceback", stderr)

    def test_version_is_v08_for_every_command(self) -> None:
        for argv in (["--version"], ["compact", "--version"], ["calc", "--version"], ["read", "--version"]):
            with self.subTest(argv=argv):
                result, stdout, stderr = self.run_cli(argv)
                self.assertEqual(result, 0)
                self.assertTrue(stdout.strip().startswith("boxit 0.8.0 (languages: "))
                self.assertEqual(stderr, "")

    def test_compact_no_arguments_uses_current_folder(self) -> None:
        self.write("note.txt", "hello")
        with (
            patch("boxit.cli.Path.cwd", return_value=self.source),
            patch("boxit.ai.urlopen") as network,
        ):
            result, stdout, stderr = self.run_cli(["compact"])

        self.assertEqual(result, 0, stderr)
        self.assertIn("Created", stdout)
        self.assertIn("Tokens:", stdout)
        output = self.source / "boxit.txt"
        self.assertTrue(output.is_file())
        self.assertEqual(ET.parse(output).getroot().tag, "boxit")
        network.assert_not_called()

    def test_compact_budget_alone_and_directory_budget(self) -> None:
        self.write("sample.py", "def example():\n    return 1\n")
        cases = (
            (["compact", "50k"], self.source.resolve()),
            (["compact", str(self.source), "50k"], self.source.resolve()),
        )
        for argv, expected_source in cases:
            with self.subTest(argv=argv):
                with (
                    patch("boxit.cli.Path.cwd", return_value=self.source),
                    patch("boxit.cli.pack_project", return_value=[]) as pack,
                ):
                    result, _, stderr = self.run_cli(argv)
                self.assertEqual(result, 0, stderr)
                self.assertEqual(pack.call_args.args[0], expected_source)
                self.assertEqual(pack.call_args.kwargs["budget"], 50_000)
                self.assertEqual(pack.call_args.kwargs["code_mode"], "outline")

    def test_compact_ai_uses_each_config_strategy(self) -> None:
        strategies = {
            "symbol": ("symbol_summarize", False, False),
            "triage": ("ai_triage", True, False),
            "summary": ("ai_summarize", False, True),
        }
        for strategy, (enabled, triage, summarize) in strategies.items():
            with self.subTest(strategy=strategy):
                self.write(
                    ".boxit/config.toml",
                    f'[ai]\nstrategy = "{strategy}"\ncache = false\n',
                )
                with (
                    patch("boxit.cli.Path.cwd", return_value=self.source),
                    patch("boxit.cli.pack_project", return_value=[]) as pack,
                ):
                    result, _, stderr = self.run_cli(
                        ["compact", "-f", "export", "--ai"]
                    )
                self.assertEqual(result, 0, stderr)
                kwargs = pack.call_args.kwargs
                self.assertEqual(kwargs["ai_config"].strategy, strategy)
                self.assertEqual(kwargs["focus"], ("export",))
                self.assertEqual(kwargs[enabled], True)
                self.assertEqual(kwargs["ai_triage"], triage)
                self.assertEqual(kwargs["ai_summarize"], summarize)
                self.assertEqual(
                    kwargs["symbol_summarize"], strategy == "symbol"
                )

    def test_compact_without_ai_is_offline(self) -> None:
        self.write(
            "sample.py",
            "def example():\n    value = 1\n    print(value)\n    return value\n",
        )
        with (
            patch("boxit.cli.Path.cwd", return_value=self.source),
            patch("boxit.ai.urlopen") as network,
        ):
            result, _, stderr = self.run_cli(
                ["compact", "-f", "export", "-o", str(self.output)]
            )
        self.assertEqual(result, 0, stderr)
        network.assert_not_called()
        self.assertTrue(self.output.is_file())
        self.assertNotIn("@boxit-summary", self.output.read_text(encoding="utf-8"))

    def test_calc_text_and_json_do_not_write_a_bundle(self) -> None:
        self.write(
            "sample.py",
            "def long_function(value):\n"
            "    result = value + 1\n"
            "    print(result)\n"
            "    return result\n",
        )
        self.write("notes.txt", "some notes\n")

        result, stdout, stderr = self.run_cli(["calc", str(self.source)])
        self.assertEqual(result, 0, stderr)
        for text in (
            "Mode",
            "full",
            "compact",
            "Estimated",
            "Exact",
            "Est ms",
            "Exact ms",
            "Diff:",
            "Time:",
            "Top 5 files (full):",
            "Type distribution (compact):",
        ):
            self.assertIn(text, stdout)
        self.assertFalse((self.source / "boxit.txt").exists())

        payload = self.read_json(["calc", str(self.source), "--json"])
        self.assertEqual(set(payload), {"full", "compact", "diff_pct"})
        for mode in ("full", "compact"):
            section = payload[mode]
            self.assertGreaterEqual(section["file_count"], 1)
            self.assertGreaterEqual(section["est_tokens"], 0)
            self.assertGreaterEqual(section["est_ms"], 0)
            self.assertIsNone(section["exact_tokens"])
            self.assertIsNone(section["exact_ms"])
            self.assertIsInstance(section["top_files"], list)
            self.assertIsInstance(section["by_type"], list)
        self.assertIsNotNone(payload["diff_pct"])
        self.assertFalse((self.source / "boxit.txt").exists())

    def test_calc_exact_uses_mocked_tiktoken(self) -> None:
        self.write(
            "sample.py",
            "def long_function(value):\n"
            "    result = value + 1\n"
            "    print(result)\n"
            "    return result\n",
        )
        encoding = Mock()
        encoding.encode.side_effect = (
            lambda text, disallowed_special=(): list(text.encode("utf-8"))
        )
        tiktoken = types.ModuleType("tiktoken")
        tiktoken.get_encoding = Mock(return_value=encoding)
        with patch.dict(sys.modules, {"tiktoken": tiktoken}):
            payload = self.read_json(
                ["calc", str(self.source), "--exact", "--json"]
            )

        full = payload["full"]
        compact = payload["compact"]
        self.assertIsNotNone(full["exact_tokens"])
        self.assertIsNotNone(compact["exact_tokens"])
        expected = round(
            (full["exact_tokens"] - compact["exact_tokens"])
            / full["exact_tokens"]
            * 100,
            2,
        )
        self.assertEqual(payload["diff_pct"], expected)
        self.assertGreaterEqual(full["exact_ms"], 0)
        self.assertGreaterEqual(compact["exact_ms"], 0)
        tiktoken.get_encoding.assert_called_with("o200k_base")
        self.assertGreaterEqual(encoding.encode.call_count, 2)

    def test_calc_exact_missing_tiktoken_is_a_clean_error(self) -> None:
        self.write("note.txt", "hello")
        with patch.dict(sys.modules, {"tiktoken": None}):
            result, stdout, stderr = self.run_cli(
                ["calc", str(self.source), "--exact"]
            )
        self.assertEqual(result, 1)
        self.assertEqual(stdout, "")
        self.assertIn("Exact token counting requires tiktoken", stderr)
        self.assertIn("uv tool install", stderr)
        self.assertNotIn("Traceback", stderr)

    def test_count_exact_tokens_allows_literal_special_tokens(self) -> None:
        from boxit.tokens import count_exact_tokens

        text = "prefix <|endoftext|> suffix"

        def fake_encode(
            value: str,
            *,
            disallowed_special: tuple[str, ...] | str = "all",
        ) -> list[int]:
            if disallowed_special != () and "<|endoftext|>" in value:
                raise ValueError(
                    "Encountered text corresponding to disallowed special token '<|endoftext|>'."
                )
            return list(value.encode("utf-8"))

        encoding = Mock()
        encoding.encode.side_effect = fake_encode
        tiktoken = types.ModuleType("tiktoken")
        tiktoken.get_encoding = Mock(return_value=encoding)
        with patch.dict(sys.modules, {"tiktoken": tiktoken}):
            count = count_exact_tokens(text)

        self.assertEqual(count, len(text.encode("utf-8")))
        tiktoken.get_encoding.assert_called_once_with("o200k_base")
        encoding.encode.assert_called_once_with(text, disallowed_special=())

    def test_read_auto_modes_for_code_json_and_binary(self) -> None:
        self.write(
            "sample.py",
            "def long_function(value):\n"
            "    result = value + 1\n"
            "    print(result)\n"
            "    return result\n",
        )
        self.write(
            "sample.js",
            "export function longFunction(value) {\n"
            "  const result = value + 1;\n"
            "  console.log(result);\n"
            "  return result;\n"
            "}\n",
        )
        self.write(
            "data.json",
            json.dumps(
                [
                    {"index": index, "padding": "x" * 1000}
                    for index in range(5)
                ]
            ),
        )
        self.write("image.bin", b"\x00\x01\x02\xff")
        cases = (
            ("sample.py", "outline", []),
            ("sample.js", "outline", []),
            ("data.json", "schema+sample", ["--sample-size", "1"]),
            ("image.bin", "metadata", []),
        )
        for target, mode, extra in cases:
            with self.subTest(target=target):
                payload = self.read_json(
                    ["read", target, "--root", str(self.source), "--json", *extra]
                )
                self.assertEqual(payload["path"], target)
                self.assertEqual(payload["mode"], mode)
                if target == "image.bin":
                    self.assertIsNone(payload["content"])
                    self.assertEqual(payload["est_tokens"], 0)
                    self.assertEqual(payload["media_type"], "application/octet-stream")
                    self.assertEqual(len(payload["sha256"]), 64)
                else:
                    self.assertIsInstance(payload["content"], str)
                if target == "data.json":
                    data = json.loads(payload["content"])
                    self.assertIn("schema", data)
                    self.assertEqual(data["total_items"], 5)
                    self.assertEqual(len(data["sample"]), 1)

    def test_read_full_and_list_symbols(self) -> None:
        source = (
            "class Example:\n"
            "    def method(self):\n"
            "        return 'ä'\n"
            "\n"
            "def helper():\n"
            "    return 1\n"
        )
        self.write("sample.py", source)
        full = self.read_json(
            ["read", "sample.py", "--root", str(self.source), "--full", "--json"]
        )
        self.assertEqual(full["mode"], "full")
        self.assertEqual(full["content"], source)

        listed = self.read_json(
            ["read", "sample.py", "--root", str(self.source), "--list", "--json"]
        )
        self.assertEqual(listed["mode"], "symbols")
        names = {symbol["name"] for symbol in listed["symbols"]}
        self.assertIn("Example", names)
        self.assertIn("Example.method", names)
        self.assertIn("helper", names)
        self.assertTrue(all("source" not in symbol for symbol in listed["symbols"]))

        result, stdout, stderr = self.run_cli(
            ["read", "sample.py", "--root", str(self.source), "--list"]
        )
        self.assertEqual(result, 0, stderr)
        self.assertIn("Example.method", stdout)
        self.assertIn("lines", stdout)

    def test_read_symbol_extraction_non_ascii_python(self) -> None:
        self.write(
            "unicode.py",
            '"""Grüße"""\n\n'
            "def café():\n"
            "    value = 'ä'\n"
            "    return value\n",
        )
        payload = self.read_json(
            ["read", "unicode.py", "café", "--root", str(self.source), "--json"]
        )
        self.assertEqual(payload["mode"], "symbol")
        self.assertEqual(payload["symbol"], "café")
        self.assertIn("def café()", payload["content"])
        self.assertIn("ä", payload["content"])
        self.assertGreaterEqual(payload["start_line"], 1)
        self.assertGreaterEqual(payload["end_line"], payload["start_line"])
        self.assertGreater(payload["est_tokens"], 0)

    def test_read_js_and_ts_class_methods(self) -> None:
        source = (
            "export class Example {\n"
            "  method() {\n"
            "    return 'ä';\n"
            "  }\n"
            "}\n"
        )
        for suffix in (".js", ".ts"):
            target = f"methods{suffix}"
            self.write(target, source)
            with self.subTest(suffix=suffix):
                listed = self.read_json(
                    ["read", target, "--root", str(self.source), "--list", "--json"]
                )
                names = {symbol["name"] for symbol in listed["symbols"]}
                self.assertIn("Example.method", names)
                extracted = self.read_json(
                    ["read", target, "method", "--root", str(self.source), "--json"]
                )
                self.assertEqual(extracted["mode"], "symbol")
                self.assertEqual(extracted["symbol"], "Example.method")
                self.assertIn("method()", extracted["content"])
                self.assertIn("ä", extracted["content"])

    def test_read_max_tokens_truncates_whole_lines_and_json(self) -> None:
        self.write("lines.txt", "one\ntwo\nthree\nfour\n")
        payload = self.read_json(
            [
                "read",
                "lines.txt",
                "--root",
                str(self.source),
                "--max-tokens",
                "2",
                "--json",
            ]
        )
        self.assertTrue(payload["truncated"])
        self.assertEqual(payload["content"], "one\ntwo\n")
        self.assertLessEqual(payload["est_tokens"], 2)
        self.assertNotIn("three", payload["content"])
        self.assertNotIn("four", payload["content"])

    def test_read_rejects_traversal_and_symlinks(self) -> None:
        outside = self.base / "outside.txt"
        outside.write_text("outside", encoding="utf-8")
        self.assert_read_rejected("../outside.txt", "..")
        self.assert_read_rejected(str(outside), "inside")
        self.assert_read_rejected("..\\outside.txt", "..")

        (self.source / "linked.txt").symlink_to(outside)
        self.assert_read_rejected("linked.txt", "symlink")
        outside_dir = self.base / "outside-dir"
        outside_dir.mkdir()
        (outside_dir / "file.txt").write_text("outside", encoding="utf-8")
        (self.source / "linked-dir").symlink_to(
            outside_dir, target_is_directory=True
        )
        self.assert_read_rejected("linked-dir/file.txt", "symlink")

    def test_read_rejects_secrets_gitignore_and_hard_excludes(self) -> None:
        for target in (".env", "credentials.json", "private.key"):
            self.write(target, "")
            with self.subTest(secret=target):
                self.assert_read_rejected(target, "secret")

        self.write(".gitignore", "ignored.txt\n")
        self.write("ignored.txt", "not readable by default")
        self.assert_read_rejected("ignored.txt", "excluded")
        allowed = self.read_json(
            [
                "read",
                "ignored.txt",
                "--root",
                str(self.source),
                "--no-gitignore",
                "--json",
            ]
        )
        self.assertEqual(allowed["content"], "not readable by default")

        for target in (".git/config", "dist/generated.txt", "app.min.js"):
            self.write(target, "dummy")
            with self.subTest(hard_exclude=target):
                self.assert_read_rejected(target, "hard-excluded")
        self.assert_read_rejected("app.min.js", "hard-excluded", "--no-gitignore")

    def test_calc_rejects_symlink_root_and_config_traversal(self) -> None:
        root_link = self.base / "root-link"
        root_link.symlink_to(self.source, target_is_directory=True)
        result, stdout, stderr = self.run_cli(["calc", str(root_link)])
        self.assertEqual(result, 1)
        self.assertEqual(stdout, "")
        self.assertIn("not a directory", stderr)

        self.write(".boxit/config.toml", '[pack]\noutput = "../outside.txt"\n')
        result, stdout, stderr = self.run_cli(["calc", str(self.source)])
        self.assertEqual(result, 1)
        self.assertEqual(stdout, "")
        self.assertIn("inside", stderr)
        self.assertNotIn("Traceback", stderr)

    def test_calc_excludes_symlinks_secrets_gitignore_and_hard_excludes(self) -> None:
        self.write("normal.txt", "normal")
        self.write(".gitignore", "ignored.txt\n")
        self.write("ignored.txt", "ignored")
        self.write(".env", "")
        self.write("credentials.json", "{}")
        self.write("private.key", "")
        self.write("app.min.js", "dummy")
        self.write("dist/generated.txt", "dummy")
        self.write(".git/config", "dummy")
        outside = self.base / "outside.txt"
        outside.write_text("outside", encoding="utf-8")
        (self.source / "linked.txt").symlink_to(outside)

        real_read_text = packager._read_text

        def guarded_read_text(path: Path, encoding: str = "utf-8") -> str:
            parts = Path(path).parts
            if (
                Path(path).name
                in {
                    ".env",
                    "credentials.json",
                    "private.key",
                    "app.min.js",
                    "ignored.txt",
                    "linked.txt",
                    "outside.txt",
                }
                or "dist" in parts
                or ".git" in parts
            ):
                raise AssertionError(f"forbidden read: {path}")
            return real_read_text(path, encoding)

        with patch("boxit.packager._read_text", side_effect=guarded_read_text):
            payload = self.read_json(["calc", str(self.source), "--json"])
        full_paths = {item["path"] for item in payload["full"]["top_files"]}
        self.assertEqual(full_paths, {"normal.txt", ".gitignore"})
        self.assertEqual(payload["full"]["file_count"], 2)
        warnings = payload["full"]["warnings"] + payload["compact"]["warnings"]
        for fragment in (
            "ignored.txt",
            ".env",
            "credentials.json",
            "private.key",
            "app.min.js",
            "dist/",
            ".git/",
            "linked.txt",
        ):
            self.assertTrue(
                any(fragment in warning for warning in warnings),
                f"missing warning for {fragment}: {warnings}",
            )
        self.assertFalse((self.source / "boxit.txt").exists())

    def test_copy_flags_use_mocked_subprocess(self) -> None:
        self.write("note.txt", "hello")
        for flag, name in (("-c", "short"), ("--copy", "long")):
            with self.subTest(flag=flag):
                output = self.base / f"copy-{name}.txt"
                with (
                    patch("boxit.clipboard._commands", return_value=[["pbcopy"]]),
                    patch("boxit.clipboard.shutil.which", return_value="/usr/bin/pbcopy"),
                    patch("boxit.clipboard.subprocess.run") as run,
                ):
                    result, stdout, stderr = self.run_cli(
                        ["compact", str(self.source), "-o", str(output), flag]
                    )
                self.assertEqual(result, 0, stderr)
                self.assertIn("Copied to clipboard", stdout)
                run.assert_called_once_with(
                    ["pbcopy"],
                    input=output.read_text(encoding="utf-8"),
                    text=True,
                    check=True,
                )

        output = self.base / "copy-failure.txt"
        with (
            patch("boxit.clipboard._commands", return_value=[["pbcopy"]]),
            patch("boxit.clipboard.shutil.which", return_value="/usr/bin/pbcopy"),
            patch(
                "boxit.clipboard.subprocess.run",
                side_effect=subprocess.CalledProcessError(1, ["pbcopy"]),
            ),
        ):
            result, _, stderr = self.run_cli(
                ["compact", str(self.source), "-o", str(output), "--copy"]
            )
        self.assertEqual(result, 1)
        self.assertIn("Clipboard command pbcopy failed", stderr)
        self.assertNotIn("Traceback", stderr)

    def test_quiet_skip_summary_and_verbose_warnings(self) -> None:
        self.write("normal.txt", "hello")
        self.write(".git/config", "dummy")
        quiet_output = self.base / "quiet.txt"
        verbose_output = self.base / "verbose.txt"

        result, _, stderr = self.run_cli(
            ["compact", str(self.source), "-o", str(quiet_output)]
        )
        self.assertEqual(result, 0)
        self.assertIn("Skipped 1 ignored/generated paths", stderr)
        self.assertNotIn(".git/", stderr)

        result, _, stderr = self.run_cli(
            ["compact", str(self.source), "-o", str(verbose_output), "-v"]
        )
        self.assertEqual(result, 0)
        self.assertIn(".git/", stderr)
        self.assertIn("skipped generated/VCS directory", stderr)
        self.assertNotIn("Skipped 1", stderr)

    def test_case_insensitive_hard_exclude_aliases(self) -> None:
        self.write(".GIT/config", "git config sentinel")
        self.write("UV.LOCK", "lock sentinel")
        self.write("normal.txt", "normal")
        root = self.source.resolve()

        with _case_insensitive_filesystem():
            for target in (".GIT/config", "UV.LOCK"):
                with self.subTest(target=target):
                    self.assert_read_rejected(target, "hard-excluded", root=root)
            payload = self.read_json(["calc", str(root), "--json"])

        self.assertEqual(payload["full"]["file_count"], 1)
        self.assertEqual(
            {item["path"] for item in payload["full"]["top_files"]},
            {"normal.txt"},
        )

    def test_case_insensitive_cache_aliases(self) -> None:
        self.write(".BOXIT/CACHE/entry.json", '{"cached": "secret"}')
        self.write("normal.txt", "normal")
        root = self.source.resolve()

        with _case_insensitive_filesystem():
            self.assert_read_rejected(
                ".BOXIT/CACHE/entry.json", "cache", root=root
            )
            payload = self.read_json(["calc", str(root), "--json"])

        self.assertEqual(payload["full"]["file_count"], 1)
        self.assertEqual(
            {item["path"] for item in payload["full"]["top_files"]},
            {"normal.txt"},
        )

    def test_gitignore_rules_match_case_insensitive_aliases(self) -> None:
        self.write(".gitignore", "ignored.txt\n")
        self.write("IGNORED.TXT", "ignored sentinel")
        self.write("normal.txt", "normal")
        root = self.source.resolve()

        with _case_insensitive_filesystem():
            self.assert_read_rejected("IGNORED.TXT", "excluded", root=root)
            payload = self.read_json(["calc", str(root), "--json"])

        self.assertEqual(payload["full"]["file_count"], 2)
        self.assertEqual(
            {item["path"] for item in payload["full"]["top_files"]},
            {".gitignore", "normal.txt"},
        )

    def test_case_insensitive_config_output_alias_is_rejected(self) -> None:
        self.write(".boxit/config.toml", '[pack]\noutput = "boxit.txt"\n')
        root = self.source.resolve()
        (root / ".BOXIT").mkdir(exist_ok=True)
        config_path = root / ".boxit" / "config.toml"
        original_config = config_path.read_text(encoding="utf-8")
        alias_output = root / ".BOXIT" / "CONFIG.TOML"

        with (
            _case_insensitive_filesystem(),
            # Isolate the config guard from the generic overwrite check.
            patch("boxit.packager._can_replace_output", return_value=True),
        ):
            result, stdout, stderr = self.run_cli(
                ["compact", str(root), "-o", str(alias_output)]
            )

        self.assertEqual(result, 1, stderr)
        self.assertEqual(stdout, "")
        self.assertEqual(config_path.read_text(encoding="utf-8"), original_config)

    def test_read_and_calc_reject_symlinked_root_ancestors(self) -> None:
        real_base = self.base.resolve()
        real_root = real_base / "symlink-project"
        nested = real_root / "nested"
        nested.mkdir(parents=True)
        (nested / "note.txt").write_text("inside", encoding="utf-8")
        root_link = real_base / "root-link"
        try:
            root_link.symlink_to(real_root, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlinks unavailable: {exc}")
        supplied_root = root_link / "nested"

        control = self.read_json(
            ["read", "note.txt", "--root", str(nested), "--json"]
        )
        self.assertEqual(control["content"], "inside")
        control_calc = self.read_json(["calc", str(nested), "--json"])
        self.assertEqual(control_calc["full"]["file_count"], 1)

        for argv in (
            ["read", "note.txt", "--root", str(supplied_root), "--json"],
            ["calc", str(supplied_root), "--json"],
        ):
            with self.subTest(command=argv[0]):
                result, stdout, stderr = self.run_cli(argv)
                self.assertEqual(result, 1)
                self.assertEqual(stdout, "")
                self.assertNotIn("Traceback", stderr)

    def test_calc_compact_matches_compact_command_with_config_policy(self) -> None:
        self.write(
            "sample.py",
            "def long_function(value):\n"
            "    result = value + 1\n"
            "    print(result)\n"
            "    return result\n",
        )
        self.write("keep.txt", "keep")
        self.write("drop.txt", "drop")
        self.write(
            ".boxit/config.toml",
            '[pack]\nbudget = 0\nfocus = ["keep.txt"]\n',
        )
        root = self.source.resolve()
        full_read = self.read_json(
            ["read", "sample.py", "--root", str(root), "--full", "--json"]
        )

        output = self.base / "config-policy-compact.txt"
        result, _, stderr = self.run_cli(
            ["compact", str(root), "-o", str(output)]
        )
        self.assertEqual(result, 0, stderr)
        xml_root = ET.parse(output).getroot()
        manifest = {
            entry.attrib["path"]: entry.attrib
            for entry in xml_root.find("manifest")
        }
        compact_content = {
            file_element.attrib["path"]: int(
                manifest[file_element.attrib["path"]]["est_tokens"]
            )
            for file_element in xml_root.find("files")
            if file_element.find("content") is not None
        }
        self.assertEqual(manifest["drop.txt"]["action"], "metadata")

        payload = self.read_json(["calc", str(root), "--json"])
        full_paths = {item["path"] for item in payload["full"]["top_files"]}
        self.assertTrue(
            {"sample.py", "keep.txt", "drop.txt"}.issubset(full_paths)
        )
        full_sample = next(
            item
            for item in payload["full"]["top_files"]
            if item["path"] == "sample.py"
        )
        self.assertEqual(full_sample["est_tokens"], full_read["est_tokens"])
        self.assertEqual(payload["compact"]["file_count"], len(compact_content))
        self.assertEqual(
            payload["compact"]["est_tokens"], sum(compact_content.values())
        )
        self.assertEqual(
            {
                item["path"]: item["est_tokens"]
                for item in payload["compact"]["top_files"]
            },
            compact_content,
        )

    def test_case_only_root_alias_output_is_rejected(self) -> None:
        source = self.base / "Project"
        output = self.base / "project" / ".GIT" / "new.txt"
        with _case_insensitive_filesystem():
            with self.assertRaisesRegex(ValueError, "hard-excluded"):
                packager._ensure_output_allowed(output, source)

    @unittest.skipUnless(sys.platform == "darwin", "macOS temp alias regression")
    def test_absolute_root_resolves_symlink_aware_dotdot(self) -> None:
        supplied = Path("/tmp/..")
        self.assertEqual(packager._absolute_root(supplied, "root"), supplied.resolve())

    def test_case_only_scan_output_is_excluded(self) -> None:
        source = self.base / "Project"
        source.mkdir(exist_ok=True)
        (source / "README.md").write_text("hello", encoding="utf-8")
        output = self.base / "project" / "README.MD"
        with _case_insensitive_filesystem():
            results, _ = packager._collect_files(
                source, output, "full", 100, True, (), "full", None, ()
            )
        self.assertNotIn("README.md", {result.path for result in results})

    @unittest.skipUnless(sys.platform == "darwin", "macOS root alias regression")
    def test_system_root_aliases_and_absolute_alias_read(self) -> None:
        from boxit.cli import _resolve_source
        from boxit.query import _root_paths, read_project_file

        self.assertEqual(_root_paths(Path("/tmp"))[1], Path("/tmp").resolve())
        self.assertEqual(_resolve_source(Path("/tmp")), Path("/tmp").resolve())
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            real = Path(directory)
            (real / "note.txt").write_text("alias ok", encoding="utf-8")
            alias_root = Path("/tmp") / ".." / "tmp" / real.name
            alias_target = Path("/tmp") / real.name / "note.txt"
            result = read_project_file(alias_root, alias_target)
            self.assertEqual(result["content"], "alias ok")

    def test_calc_full_data_is_not_sampled(self) -> None:
        self.write(
            ".boxit/config.toml",
            '[pack]\ndata_mode = "schema+sample"\nsample_size = 1\n',
        )
        self.write(
            "data.json",
            json.dumps([{"text": character * 1000} for character in "xyz"]),
        )
        payload = self.read_json(["calc", str(self.source), "--json"])
        self.assertGreater(
            payload["full"]["est_tokens"], payload["compact"]["est_tokens"]
        )


if __name__ == "__main__":
    unittest.main()
