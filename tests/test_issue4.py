from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from xml.etree import ElementTree as ET

from boxit.ai import (
    AIConfig,
    AIError,
    _cache_key,
    _parse_symbol_summary_response,
    _request_json,
    parse_ai_config,
    summarize_text,
    triage_manifest,
)
from boxit.cli import main
from boxit.config import load_config
from boxit.packager import pack_project


class FakeResponse:
    def __init__(self, payload: dict):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")


def response_with_content(content: str) -> dict:
    return {"choices": [{"message": {"content": content}}]}


class Issue4Tests(unittest.TestCase):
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

    def test_opt_in_and_ai_config(self) -> None:
        config = load_config(self.source)
        self.assertEqual(config.ai.endpoint, "http://127.0.0.1:11434/v1")
        self.assertEqual(config.ai.model, "llama3.2")
        self.assertEqual(config.ai.summarize_over_tokens, 12000)
        self.assertTrue(config.ai.cache)

        self.write(
            ".boxit/config.toml",
            '[ai]\nendpoint = "http://localhost:9999/v1"\nmodel = "test-model"\nsummarize_over_tokens = 5\ncache = false\n',
        )
        config = load_config(self.source)
        self.assertEqual(config.ai.endpoint, "http://localhost:9999/v1")
        self.assertEqual(config.ai.model, "test-model")
        self.assertEqual(config.ai.summarize_over_tokens, 5)
        self.assertFalse(config.ai.cache)

        self.write(".boxit/config.toml", '[ai]\napi_key = "secret"\n')
        with self.assertRaises(ValueError):
            load_config(self.source)
        self.write(".boxit/config.toml", '[ai]\ncache = "yes"\n')
        with self.assertRaises(ValueError):
            load_config(self.source)
        self.write(".boxit/config.toml", '[ai]\nsummarize_over_tokens = true\n')
        with self.assertRaises(ValueError):
            load_config(self.source)

        (self.source / ".boxit" / "config.toml").unlink()
        with patch("boxit.ai.urlopen") as mocked:
            pack_project(self.source, self.output)
            mocked.assert_not_called()
        with patch("boxit.ai.urlopen") as mocked:
            result, _, _ = self.run_cli(
                ["compact", str(self.source), "-o", str(self.output)]
            )
            self.assertEqual(result, 0)
            mocked.assert_not_called()

    def test_ai_timeout_config_and_request(self) -> None:
        self.assertEqual(parse_ai_config({}).timeout, 30.0)
        for value in (1, 1.5, 2.0):
            with self.subTest(value=value):
                timeout = parse_ai_config({"timeout": value}).timeout
                self.assertEqual(timeout, float(value))
                self.assertIsInstance(timeout, float)

        for value in (
            True,
            False,
            0,
            0.0,
            -1,
            -0.5,
            "30",
            None,
            [],
            {},
            float("nan"),
            float("inf"),
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_ai_config({"timeout": value})

        self.write(".boxit/config.toml", "[ai]\ntimeout = 2\n")
        self.assertEqual(load_config(self.source).ai.timeout, 2.0)

        config = AIConfig(cache=False, timeout=1.25)
        with patch(
            "boxit.ai.urlopen", return_value=FakeResponse(response_with_content("summary"))
        ) as mocked:
            _request_json(config, {}, "timeout-key", self.base / "cache", source_root=self.base)
        self.assertEqual(mocked.call_args.kwargs["timeout"], 1.25)

    def test_symbol_json_fences_and_schema_normalization(self) -> None:
        cases = [
            (
                "```json\n{\"role\":\"does work\",\"calls\":\"helper\",\"risks\":null}\n```",
                {"role": "does work", "calls": ["helper"], "risks": []},
            ),
            (
                "Result:\n{\"summary\":\"does work\"}\nDone",
                {"role": "does work", "calls": [], "risks": []},
            ),
            (
                "Note {\"foo\":1}\n{\"role\":\"does work\",\"calls\":[]}",
                {"role": "does work", "calls": [], "risks": []},
            ),
            (
                "```json\n{\"foo\":1}\n{\"role\":\"does work\",\"calls\":[]}\n```",
                {"role": "does work", "calls": [], "risks": []},
            ),
            (
                "{\"role\":\"does work\",\"calls\":\"helper\",\"risks\":\"risk\"}",
                {"role": "does work", "calls": ["helper"], "risks": ["risk"]},
            ),
            (
                "{\"role\":\"does work\",\"calls\":[{\"name\":\"foo\"},{\"symbol\":\"bar\"}],\"risks\":[{\"risk\":\"risk one\"},{\"description\":\"risk two\"}]}",
                {"role": "does work", "calls": ["foo", "bar"], "risks": ["risk one", "risk two"]},
            ),
            (
                "{\"role\":\"does work\",\"calls\":{\"name\":\"foo\"},\"risks\":{\"description\":\"risk\"}}",
                {"role": "does work", "calls": ["foo"], "risks": ["risk"]},
            ),
        ]
        for content, expected in cases:
            with self.subTest(content=content):
                self.assertEqual(
                    _parse_symbol_summary_response(response_with_content(content)), expected
                )
        with self.assertRaisesRegex(AIError, "missing key 'role'"):
            _parse_symbol_summary_response(response_with_content("{\"calls\":[]}"))
        with self.assertRaisesRegex(AIError, "calls.*list"):
            _parse_symbol_summary_response(
                response_with_content("{\"role\":\"x\",\"calls\":[1]}")
            )
        with self.assertRaisesRegex(AIError, "calls.*list"):
            _parse_symbol_summary_response(
                response_with_content("{\"role\":\"x\",\"calls\":[{}]}")
            )
        with self.assertRaisesRegex(AIError, "JSON decode error"):
            _parse_symbol_summary_response(response_with_content("not json"))

    def test_ai_error_reasons(self) -> None:
        config = AIConfig(cache=False)
        cache_dir = self.base / "cache"
        with patch(
            "boxit.ai.urlopen",
            side_effect=HTTPError("http://localhost", 429, "too many", {}, None),
        ):
            with self.assertRaisesRegex(AIError, "HTTP 429"):
                _request_json(config, {}, "key", cache_dir, source_root=self.base)
        with patch("boxit.ai.urlopen", side_effect=TimeoutError("timeout")):
            with self.assertRaisesRegex(AIError, "timeout"):
                _request_json(config, {}, "key", cache_dir, source_root=self.base)

        class RawResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b"not-json"

        with patch("boxit.ai.urlopen", return_value=RawResponse()):
            with self.assertRaisesRegex(AIError, "JSON decode error"):
                _request_json(config, {}, "key", cache_dir, source_root=self.base)

    def test_triage_valid_mapping_and_secret_exclusion(self) -> None:
        self.write("a.py", "def long_function() -> int:\n    result = 1 + 2 + 3 + 4 + 5\n    print(result)\n    return result\n" + "    print('padding')\n" * 20)
        self.write("b.js", "export function other() {\n  console.log('one');\n  console.log('two');\n}\n")
        self.write(".env", "SECRET=do-not-send")
        config = AIConfig()
        response = response_with_content(json.dumps({"a.py": "outline", "b.js": "metadata"}))

        with patch("boxit.ai.urlopen", return_value=FakeResponse(response)) as mocked:
            warnings = pack_project(
                self.source,
                self.output,
                ai_config=config,
                ai_triage=True,
                focus=("a",),
                budget=1000,
            )

        self.assertFalse(any("AI triage failed" in warning for warning in warnings))
        self.assertEqual(mocked.call_count, 1)
        request_body = mocked.call_args.args[0].data.decode("utf-8")
        self.assertNotIn("do-not-send", request_body)
        self.assertNotIn(".env", request_body)
        self.assertEqual(self.action("a.py"), "outline")
        self.assertEqual(self.action("b.js"), "metadata")
        self.assertIsNone(self.content("b.js"))
        self.assertEqual(self.entries()["b.js"].attrib["reason"], "ai triage")
        self.assertEqual(self.action(".env"), "excluded")
        self.assertNotIn("sha256", self.entries()[".env"].attrib)

    def test_triage_invalid_and_timeout_fall_back(self) -> None:
        self.write("a.py", "def long_function() -> int:\n    result = 1 + 2 + 3 + 4 + 5\n    print(result)\n    return result\n")
        config = AIConfig()
        for response in (
            response_with_content("not json"),
            response_with_content(json.dumps({"unknown.py": "outline"})),
            response_with_content(json.dumps({"a.py": []})),
        ):
            with self.subTest(response=response):
                with patch("boxit.ai.urlopen", return_value=FakeResponse(response)):
                    warnings = pack_project(
                        self.source,
                        self.output,
                        ai_config=config,
                        ai_triage=True,
                        focus=("a",),
                        budget=1,
                    )
                self.assertTrue(any("AI triage failed" in warning for warning in warnings))

        with patch("boxit.ai.urlopen", side_effect=TimeoutError("timeout")):
            warnings = pack_project(
                self.source,
                self.output,
                ai_config=config,
                ai_triage=True,
                focus=("a",),
                budget=1,
            )
        self.assertTrue(any("AI triage failed" in warning for warning in warnings))

    def test_overflow_summary_and_cache_hit(self) -> None:
        big_source = "def big() -> int:\n    result = 1 + 2 + 3 + 4 + 5\n    print(result)\n    return result\n" + "# padding\n" * 100
        self.write("big.py", big_source)
        self.write("small.py", "def small(): pass\n")
        config = AIConfig(summarize_over_tokens=100)
        response = response_with_content("short summary")

        with patch("boxit.ai.urlopen", return_value=FakeResponse(response)) as mocked:
            pack_project(self.source, self.output, ai_config=config, ai_summarize=True)
            self.assertEqual(mocked.call_count, 1)
            self.assertEqual(self.action("big.py"), "summarized")
            self.assertEqual(self.content("big.py"), "short summary")
            self.assertEqual(self.action("small.py"), "included")

        second_output = self.base / "second.txt"
        with patch("boxit.ai.urlopen") as mocked:
            pack_project(self.source, second_output, ai_config=config, ai_summarize=True)
            mocked.assert_not_called()
        self.assertEqual(self.action("big.py", second_output), "summarized")
        self.assertEqual(self.output.read_text(encoding="utf-8"), second_output.read_text(encoding="utf-8"))
        cache_files = list((self.source / ".boxit" / "cache").glob("*.json"))
        self.assertTrue(cache_files)
        self.assertNotIn("BOXIT_AI_API_KEY", cache_files[0].read_text(encoding="utf-8"))

    def test_summary_not_shorter_and_timeout_fall_back(self) -> None:
        self.write("big.py", "def big() -> int:\n    result = 1 + 2 + 3\n    print(result)\n    return result\n")
        config = AIConfig(summarize_over_tokens=1)
        long_response = response_with_content("x" * 10000)
        with patch("boxit.ai.urlopen", return_value=FakeResponse(long_response)):
            warnings = pack_project(self.source, self.output, ai_config=config, ai_summarize=True)
        self.assertTrue(any("AI summary failed" in warning for warning in warnings))
        self.assertNotEqual(self.action("big.py"), "summarized")

        with patch("boxit.ai.urlopen", side_effect=TimeoutError("timeout")):
            warnings = pack_project(self.source, self.output, ai_config=config, ai_summarize=True)
        self.assertTrue(any("AI summary failed" in warning for warning in warnings))
        self.assertNotEqual(self.action("big.py"), "summarized")

    def test_ai_requires_focus_or_budget_and_uses_config_model(self) -> None:
        self.write("big.py", "def big() -> int:\n    result = 1 + 2 + 3\n    print(result)\n    return result\n")
        self.write(
            ".boxit/config.toml",
            '[ai]\nstrategy = "triage"\nmodel = "custom-model"\ncache = false\n',
        )
        with patch("boxit.ai.urlopen") as mocked:
            result, _, stderr = self.run_cli(
                ["compact", str(self.source), "-o", str(self.output), "--ai"]
            )
            self.assertEqual(result, 0)
            mocked.assert_not_called()
            self.assertIn("requires --focus and/or --budget", stderr)

        def triage_response(request, timeout):
            payload = json.loads(request.data.decode("utf-8"))
            prompt = json.loads(payload["messages"][0]["content"])
            actions = {item["path"]: "full" for item in prompt["manifest"]}
            return FakeResponse(response_with_content(json.dumps(actions)))

        output = self.base / "triage.txt"
        with patch("boxit.ai.urlopen", side_effect=triage_response) as mocked:
            result, _, _ = self.run_cli(
                [
                    "compact",
                    str(self.source),
                    "-o",
                    str(output),
                    "-f",
                    "big",
                    "--ai",
                ]
            )
            self.assertEqual(result, 0)
            request = mocked.call_args.args[0]
            payload = json.loads(request.data.decode("utf-8"))
            self.assertEqual(payload["model"], "custom-model")

    def test_invalid_cache_is_retried_and_invalid_response_not_cached(self) -> None:
        self.write("a.py", "def long_function() -> int:\n    result = 1 + 2 + 3\n    print(result)\n    return result\n")
        config = AIConfig()
        manifest = [{"path": "a.py", "est_tokens": 10, "est_tokens_original": 20}]
        focus = ("a",)
        cache_dir = self.source / ".boxit" / "cache"
        cache_dir.mkdir(parents=True)
        key = _cache_key({"manifest": manifest, "model": config.model, "focus": list(focus), "mode": "triage"})
        (cache_dir / f"{key}.json").write_text(
            json.dumps(response_with_content("not json")), encoding="utf-8"
        )
        valid = response_with_content(json.dumps({"a.py": "outline"}))
        with patch("boxit.ai.urlopen", return_value=FakeResponse(valid)) as mocked:
            actions = triage_manifest(config, manifest, focus, cache_dir)
            self.assertEqual(actions, {"a.py": "outline"})
            self.assertEqual(mocked.call_count, 1)

        with patch("boxit.ai.urlopen", return_value=FakeResponse(response_with_content("not json"))):
            with self.assertRaises(AIError):
                triage_manifest(config, manifest, focus, self.base / "empty-cache")
        self.assertEqual(list((self.base / "empty-cache").glob("*.json")), [])

    def test_cache_symlink_and_malformed_endpoints_are_rejected(self) -> None:
        external = self.base / "external"
        external.mkdir()
        (self.source / ".boxit").mkdir()
        cache_link = self.source / ".boxit" / "cache"
        cache_link.symlink_to(external, target_is_directory=True)
        with patch("boxit.ai.urlopen") as mocked:
            with self.assertRaises(AIError):
                summarize_text(AIConfig(), "a.py", "content", cache_link)
            mocked.assert_not_called()
        self.assertEqual(list(external.iterdir()), [])
        pack_project(self.source, self.output)
        self.assertNotIn(".boxit/cache/", self.entries())

        for endpoint in ("http://local host/v1", "http://localhost:9999/v1?x=1"):
            with self.subTest(endpoint=endpoint), patch("boxit.ai.urlopen") as mocked:
                with self.assertRaises(AIError):
                    summarize_text(AIConfig(endpoint=endpoint), "a.py", "content", self.base / "cache")
                mocked.assert_not_called()

    def test_api_key_header_and_no_leak(self) -> None:
        self.write("big.py", "def big() -> int:\n    result = 1 + 2 + 3\n    print(result)\n    return result\n")
        config = AIConfig(summarize_over_tokens=1)
        with patch.dict(os.environ, {"BOXIT_AI_API_KEY": "super-secret-key"}):
            with patch("boxit.ai.urlopen", return_value=FakeResponse(response_with_content("summary"))) as mocked:
                pack_project(self.source, self.output, ai_config=config, ai_summarize=True)
        request = mocked.call_args.args[0]
        self.assertEqual(request.headers["Authorization"], "Bearer super-secret-key")
        self.assertNotIn("super-secret-key", request.data.decode("utf-8"))
        self.assertNotIn("super-secret-key", self.output.read_text(encoding="utf-8"))
        for cache_file in (self.source / ".boxit" / "cache").glob("*.json"):
            self.assertNotIn("super-secret-key", cache_file.read_text(encoding="utf-8"))

    def test_cache_disabled_does_not_read_or_write(self) -> None:
        cache_dir = self.source / ".boxit" / "cache"
        cache_dir.mkdir(parents=True)
        cache_file = cache_dir / "existing.json"
        cache_file.write_text('{"choices": [{"message": {"content": "cached"}}]}', encoding="utf-8")
        config = AIConfig(cache=False, summarize_over_tokens=1)
        with patch("boxit.ai.urlopen", return_value=FakeResponse(response_with_content("fresh"))) as mocked:
            result = summarize_text(config, "big.py", "long content", cache_dir)
            self.assertEqual(result, "fresh")
            self.assertEqual(mocked.call_count, 1)
        self.assertIn("cached", cache_file.read_text(encoding="utf-8"))

    def test_cache_directory_is_excluded(self) -> None:
        self.write(".boxit/cache/old.json", "cached content")
        pack_project(self.source, self.output)
        self.assertNotIn(".boxit/cache/", self.entries())
        self.assertNotIn("cached content", self.output.read_text(encoding="utf-8"))
        with self.assertRaises(ValueError):
            pack_project(self.source, self.source / ".boxit" / "cache" / "old.json")


if __name__ == "__main__":
    unittest.main()
