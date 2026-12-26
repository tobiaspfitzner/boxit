from __future__ import annotations

import ast
import io
import json
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from xml.etree import ElementTree as ET

from boxit.ai import AIConfig, parse_ai_config
from boxit.cli import main
from boxit.packager import pack_project
from boxit.symbols import _js_symbols, render_symbols


def response_with_content(content: str) -> dict:
    return {"choices": [{"message": {"content": content}}]}


def summary_content(role: str = "does work") -> str:
    return json.dumps({"role": role, "calls": ["helper"], "risks": ["none"]})


class FakeResponse:
    def __init__(self, payload: dict):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")


def big_python(name: str = "big", padding: int = 20) -> str:
    lines = [f"def {name}():", "    value = 1"]
    lines.extend(f"    value += {index}" for index in range(2, 12))
    lines.extend("    # padding padding padding padding" for _ in range(padding))
    lines.append("    return value")
    return "\n".join(lines) + "\n"


def big_js_function(name: str) -> str:
    return (
        f"export function {name}() {{\n"
        "  let value = 1;\n"
        + "".join(f"  value += {index};\n" for index in range(2, 22))
        + "  return value;\n}\n"
    )


def big_js_method() -> str:
    return (
        "export class BigClass {\n"
        "  method() {\n"
        "    let value = 1;\n"
        + "".join(f"    value += {index};\n" for index in range(2, 22))
        + "    return value;\n  }\n}\n"
    )


class SymbolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.source = self.base / "project"
        self.source.mkdir()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def render(self, text: str, name: str = "sample.py", config: AIConfig | None = None, focus=()):
        path = self.source / name
        path.write_text(text, encoding="utf-8")
        return render_symbols(
            path,
            text,
            config or AIConfig(symbol_min_tokens=20, workers=2),
            focus,
            self.source / ".boxit" / "cache",
            self.source,
        )

    def test_python_hybrid_threshold_and_focus(self) -> None:
        text = "import os\n\n" + big_python() + "\ndef small(): pass\n"
        with patch("boxit.symbols._request_json", side_effect=lambda *args, **kwargs: response_with_content(summary_content())) as request:
            rendered, action, reason, warnings = self.render(text)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(action, "summarized")
        self.assertEqual(reason, "symbol summary")
        self.assertIn("import os", rendered)
        self.assertIn("@boxit-summary", rendered)
        self.assertIn("def small(): ...", rendered)
        self.assertEqual(warnings, [])

        with patch("boxit.symbols._request_json") as request:
            focused, action, _, _ = self.render(text, focus=("big",))
        self.assertIn("def big():", focused)
        self.assertIn("return value", focused)
        self.assertIn("def small(): ...", focused)
        self.assertEqual(action, "outline")
        request.assert_not_called()

    def test_js_class_methods_and_focus(self) -> None:
        text = (
            "export class Big {\n"
            "  constructor() {\n"
            "    this.value = 1;\n"
            "    this.value += 2;\n"
            "    this.value += 3;\n"
            "    this.value += 4;\n"
            "    this.value += 5;\n"
            "  }\n"
            "  method() {\n"
            "    let value = 1;\n"
            "    value += 2;\n"
            "    value += 3;\n"
            "    value += 4;\n"
            "    value += 5;\n"
            "    return value;\n"
            "  }\n"
            "}\n"
        )
        with patch("boxit.symbols._request_json", side_effect=lambda *args, **kwargs: response_with_content(summary_content())):
            rendered, action, _, _ = self.render(text, "sample.js", AIConfig(symbol_min_tokens=1, workers=2))
        self.assertEqual(action, "summarized")
        self.assertEqual(rendered.count("@boxit-summary"), 2)
        self.assertIn("export class Big", rendered)

        with patch("boxit.symbols._request_json", side_effect=lambda *args, **kwargs: response_with_content(summary_content())) as request:
            focused, _, _, _ = self.render(text, "sample.js", AIConfig(symbol_min_tokens=1, workers=2), focus=("method",))
        self.assertEqual(request.call_count, 1)
        self.assertIn("let value = 1;", focused)
        self.assertEqual(focused.count("@boxit-summary"), 1)

    def test_js_multiline_import_and_arrow_forms(self) -> None:
        sources = {
            "imports.js": 'import {\n  foo\n} from "./thing";\nexport function big() {\n  let value = 1;\n  value += 2;\n  value += 3;\n  value += 4;\n  value += 5;\n  return value;\n}\n',
            "typed.ts": 'export const f: (x:number)=>number = (x)=>{\n  let value = 1;\n  value += 2;\n  value += 3;\n  value += 4;\n  value += 5;\n  return value;\n};\n',
            "multiline.js": 'export const f =\n  (x) => {\n    let value = 1;\n    value += 2;\n    value += 3;\n    value += 4;\n    value += 5;\n    return value;\n  };\n',
        }
        for name, text in sources.items():
            with self.subTest(name=name):
                with patch("boxit.symbols._request_json", side_effect=lambda *args, **kwargs: response_with_content(summary_content())) as request:
                    rendered, action, _, warnings = self.render(
                        text, name, AIConfig(symbol_min_tokens=1, workers=1, cache=False)
                    )
                self.assertEqual(action, "summarized")
                self.assertEqual(request.call_count, 1)
                self.assertEqual(warnings, [])
                self.assertIn("@boxit-summary", rendered)

    def test_js_tolerant_extraction_and_packaged_summaries(self) -> None:
        (self.source / "runtime.js").write_text(
            "if (ready) { const hidden = 1; }\n"
            "for (let index = 0; index < 2; index++) { const hidden = index; }\n"
            "(() => { registerChart({}); })();\n"
            "registerChart({});\n" + big_js_function("runtimeBig"),
            encoding="utf-8",
        )
        (self.source / "multi.js").write_text(
            "let a = 1, b = 2;\n" + big_js_function("multiBig"), encoding="utf-8"
        )
        (self.source / "arrows.ts").write_text(
            "const expression = x => x + 1;\n"
            + big_js_function("arrowBig")
            + big_js_method(),
            encoding="utf-8",
        )
        (self.source / "types.d.ts").write_text(
            "export interface Options { name: string; }\n"
            "export declare function make(): string;\n"
            "export declare function build(): BuildResult & { error?: string };\n"
            "export declare function load(): Promise<{ value: string }>;\n"
            "export declare const value: number;\n"
            "export default interface Foo { value: string; }\n",
            encoding="utf-8",
        )
        (self.source / ".boxit").mkdir()
        (self.source / ".boxit" / "config.toml").write_text(
            "[ai]\nsymbol_min_tokens = 1\nworkers = 1\ncache = false\n",
            encoding="utf-8",
        )
        output = self.base / "js-symbols.txt"
        with patch("boxit.ai.urlopen", return_value=FakeResponse(response_with_content(summary_content()))) as mocked:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                result = main(["pack", str(self.source), "-o", str(output), "--symbol-summarize"])
        self.assertEqual(result, 0)
        self.assertEqual(mocked.call_count, 4)
        root = ET.parse(output).getroot()
        entries = {entry.attrib["path"]: entry for entry in root.find("manifest")}
        contents = {
            element.attrib["path"]: element.find("content").text or ""
            for element in root.find("files")
        }
        for name in ("runtime.js", "multi.js", "arrows.ts"):
            self.assertEqual(entries[name].attrib["action"], "summarized")
            self.assertEqual(entries[name].attrib["reason"], "symbol summary")
        self.assertEqual(entries["types.d.ts"].attrib["action"], "included")
        self.assertEqual(contents["runtime.js"].count("@boxit-summary"), 1)
        self.assertEqual(contents["multi.js"].count("@boxit-summary"), 1)
        self.assertEqual(contents["arrows.ts"].count("@boxit-summary"), 2)
        self.assertIn("let a = 1, b = 2;", contents["multi.js"])
        self.assertIn("const expression = x => x + 1;", contents["arrows.ts"])
        self.assertNotIn("registerChart({});", contents["runtime.js"])
        self.assertIn("/* ... */", contents["runtime.js"])
        self.assertIn("export declare function make(): string;", contents["types.d.ts"])
        self.assertIn("export default interface Foo { value: string; }", contents["types.d.ts"])
        self.assertNotIn("export default null", contents["types.d.ts"])
        self.assertNotIn("@boxit-summary", contents["types.d.ts"])

    def test_js_same_line_declarations_keep_distinct_bodies(self) -> None:
        text = big_js_function("first").rstrip() + " " + big_js_function("second")
        with patch("boxit.symbols._request_json", side_effect=lambda *args, **kwargs: response_with_content(summary_content())):
            rendered, action, _, warnings = self.render(
                text, "same-line.js", AIConfig(symbol_min_tokens=1, workers=1, cache=False)
            )
        self.assertEqual(action, "summarized")
        self.assertEqual(warnings, [])
        self.assertEqual(rendered.count("@boxit-summary"), 2)
        self.assertIn("function first()", rendered)
        self.assertIn("function second()", rendered)

    def test_js_anonymous_expressions_are_skipped(self) -> None:
        text = (
            "const f = function() { return 1; };\n"
            "const C = class { method() { return 1; } };\n"
            "export function ok() { return 2; }\n"
        )
        symbols = _js_symbols(text, "expressions.js", ())
        self.assertEqual([symbol.name for symbol in symbols], ["ok"])

    def test_js_same_line_declarations_are_linear(self) -> None:
        text = " ".join(
            f"export function f{index}() {{ return {index}; }}"
            for index in range(1000)
        )
        started = time.perf_counter()
        symbols = _js_symbols(text, "same-line.js", ())
        elapsed = time.perf_counter() - started
        self.assertEqual(len(symbols), 1000)
        self.assertLess(elapsed, 0.5, f"same-line extraction took {elapsed:.3f}s")

    def test_js_typescript_return_types_keep_real_body_spans(self) -> None:
        statements = "  let value = 1;\n" + "".join(
            f"  value += {index};\n" for index in range(2, 22)
        )
        text = (
            "export function objectBig(): { value: number } {\n"
            + statements
            + "  return { value };\n}\n"
            "export function promiseBig(): Promise<{ value: number }> {\n"
            + statements
            + "  return Promise.resolve({ value });\n}\n"
        )
        with patch("boxit.symbols._request_json", side_effect=lambda *args, **kwargs: response_with_content(summary_content())):
            rendered, action, _, warnings = self.render(
                text, "types.ts", AIConfig(symbol_min_tokens=1, workers=1, cache=False)
            )
        self.assertEqual(action, "summarized")
        self.assertEqual(warnings, [])
        self.assertEqual(rendered.count("@boxit-summary"), 2)
        self.assertIn("objectBig(): { value: number }", rendered)
        self.assertIn("promiseBig(): Promise<{ value: number }>", rendered)
        self.assertNotIn("return { value }", rendered)
        self.assertNotIn("Promise.resolve", rendered)

    def test_js_parent_symbol_summary(self) -> None:
        text = (
            "export function outer() {\n"
            + big_js_function("inner").replace("export function inner", "function inner")
            + "  return inner();\n}\n"
        )
        with patch("boxit.symbols._request_json", return_value=response_with_content(summary_content())):
            rendered, action, _, warnings = self.render(
                text, "parent.js", AIConfig(symbol_min_tokens=1, workers=1, cache=False)
            )
        self.assertEqual(action, "summarized")
        self.assertEqual(warnings, [])
        self.assertEqual(rendered.count("@boxit-summary"), 1)
        self.assertIn("export function outer()", rendered)
        self.assertNotIn("function inner", rendered)

    def test_js_mixed_focus_preserves_focused_child(self) -> None:
        text = (
            "export function outer() {\n"
            + big_js_function("inner").replace("export function inner", "function inner")
            + big_js_function("sibling").replace("export function sibling", "function sibling")
            + "  return inner();\n}\n"
        )
        with patch("boxit.symbols._request_json", return_value=response_with_content(summary_content())):
            rendered, action, _, warnings = self.render(
                text, "mixed.js", AIConfig(symbol_min_tokens=1, workers=1, cache=False), focus=("inner",)
            )
        self.assertEqual(action, "summarized")
        self.assertEqual(warnings, [])
        self.assertIn("export function outer()", rendered)
        self.assertIn("function inner()", rendered)
        self.assertIn("let value = 1;", rendered)
        self.assertIn("function sibling(){/* @boxit-summary", rendered)

    def test_js_top_level_ballast_compaction(self) -> None:
        text = (
            'import { thing } from "./thing";\n'
            "export const BIG_CSS = `" + "x" * 5000 + "`;\n"
            "if (ready) { registerChart({}); }\n"
            "test(\"example\", () => { console.log(\"x\"); });\n"
            "export function small() { return 1; }\n"
        )
        with patch("boxit.symbols._request_json") as request:
            rendered, action, _, warnings = self.render(
                text, "ballast.js", AIConfig(symbol_min_tokens=400, workers=1, cache=False)
            )
        request.assert_not_called()
        self.assertEqual(action, "outline")
        self.assertEqual(warnings, [])
        self.assertIn('import { thing } from "./thing";', rendered)
        self.assertIn("export const BIG_CSS = null;", rendered)
        self.assertIn("/* ... */", rendered)
        self.assertIn("export function small() {}", rendered)
        self.assertNotIn("registerChart", rendered)

    def test_python_top_level_ballast_preserves_docstring(self) -> None:
        text = (
            '"""Module docstring."""\n'
            'BIG = "' + "x" * 500 + '"\n'
            "print(BIG)\n"
            "def big():\n"
            "    value = 1\n"
            + "".join(f"    value += {index}\n" for index in range(2, 22))
            + "    return value\n"
        )
        with patch("boxit.symbols._request_json", return_value=response_with_content(summary_content())):
            rendered, action, _, warnings = self.render(
                text, "ballast.py", AIConfig(symbol_min_tokens=1, workers=1, cache=False)
            )
        self.assertEqual(action, "summarized")
        self.assertEqual(warnings, [])
        self.assertIn('"""Module docstring."""', rendered)
        self.assertIn("BIG = ...", rendered)
        self.assertIn("def big():", rendered)
        self.assertIn("@boxit-summary", rendered)
        ast.parse(rendered)

    def test_deep_nested_js_symbols_fall_back_safely(self) -> None:
        text = "".join(f"function f{index}() {{\n" for index in range(150)) + "return 1;\n" + "}\n" * 150
        with patch("boxit.symbols._request_json") as request:
            rendered, action, _, warnings = self.render(
                text, "deep.js", AIConfig(symbol_min_tokens=1, workers=1, cache=False)
            )
        self.assertEqual(rendered, text)
        self.assertIsNone(action)
        self.assertTrue(warnings)
        request.assert_not_called()

    def test_pack_cache_hit_and_opt_in(self) -> None:
        text = big_python()
        (self.source / "sample.py").write_text(text, encoding="utf-8")
        config = AIConfig(symbol_min_tokens=20, workers=2)
        first = self.base / "first.txt"
        second = self.base / "second.txt"
        with patch("boxit.ai.urlopen", return_value=FakeResponse(response_with_content(summary_content()))) as mocked:
            pack_project(self.source, first, data_mode="full", symbol_summarize=True, ai_config=config)
            self.assertEqual(mocked.call_count, 1)
        self.assertIn("@boxit-summary", first.read_text(encoding="utf-8"))
        with patch("boxit.ai.urlopen") as mocked:
            pack_project(self.source, second, data_mode="full", symbol_summarize=True, ai_config=config)
            mocked.assert_not_called()
        self.assertEqual(first.read_text(encoding="utf-8"), second.read_text(encoding="utf-8"))
        cache_files = list((self.source / ".boxit" / "cache").glob("*.json"))
        self.assertEqual(len(cache_files), 1)
        self.assertNotIn("BOXIT_AI_API_KEY", cache_files[0].read_text(encoding="utf-8"))

        third = self.base / "third.txt"
        with patch("boxit.ai.urlopen") as mocked:
            pack_project(self.source, third, data_mode="full", ai_config=config)
            mocked.assert_not_called()
        self.assertNotIn("@boxit-summary", third.read_text(encoding="utf-8"))

    def test_cli_symbol_flag_is_opt_in(self) -> None:
        (self.source / "sample.py").write_text(big_python(), encoding="utf-8")
        (self.source / ".boxit").mkdir()
        (self.source / ".boxit" / "config.toml").write_text(
            "[ai]\nsymbol_min_tokens = 20\nworkers = 1\n", encoding="utf-8"
        )
        output = self.base / "cli.txt"
        with patch("boxit.ai.urlopen", return_value=FakeResponse(response_with_content(summary_content()))) as mocked:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                result = main(["pack", str(self.source), "-o", str(output), "--symbol-summarize"])
        self.assertEqual(result, 0)
        self.assertEqual(mocked.call_count, 1)
        self.assertIn("@boxit-summary", output.read_text(encoding="utf-8"))

        second = self.base / "cli-off.txt"
        with patch("boxit.ai.urlopen") as mocked:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                result = main(["pack", str(self.source), "-o", str(second)])
        self.assertEqual(result, 0)
        mocked.assert_not_called()
        self.assertNotIn("@boxit-summary", second.read_text(encoding="utf-8"))

    def test_symbol_response_normalization_and_warning_reason(self) -> None:
        text = big_js_function("big")
        fenced = "```json\n{\"summary\":\"does work\",\"calls\":\"helper\",\"risks\":null}\n```"
        with patch("boxit.ai.urlopen", return_value=FakeResponse(response_with_content(fenced))):
            rendered, action, _, warnings = self.render(
                text, "sample.js", AIConfig(symbol_min_tokens=1, workers=1, cache=False)
            )
        self.assertEqual(action, "summarized")
        self.assertEqual(warnings, [])
        self.assertIn('"role":"does work"', rendered)
        self.assertIn('"calls":["helper"]', rendered)
        self.assertIn('"risks":[]', rendered)

        with patch(
            "boxit.ai.urlopen",
            return_value=FakeResponse(response_with_content("{\"calls\":[]}")),
        ):
            _, action, _, warnings = self.render(
                text, "sample.js", AIConfig(symbol_min_tokens=1, workers=1, cache=False)
            )
        self.assertEqual(action, "outline")
        self.assertTrue(any("missing key 'role'" in warning for warning in warnings))

    def test_partial_symbol_failure_keeps_success_and_stub(self) -> None:
        text = big_js_function("first") + big_js_function("second")

        def fake_request(config, payload, *args, **kwargs):
            symbol = json.loads(payload["messages"][0]["content"])["symbol"]
            if symbol.endswith("first"):
                return response_with_content(summary_content())
            raise TimeoutError("second failed")

        with patch("boxit.symbols._request_json", side_effect=fake_request):
            rendered, action, _, warnings = self.render(
                text, "partial.js", AIConfig(symbol_min_tokens=1, workers=1, cache=False)
            )
        self.assertEqual(action, "summarized")
        self.assertEqual(rendered.count("@boxit-summary"), 1)
        self.assertEqual(rendered.count("/* ... */"), 1)
        self.assertIn("function first()", rendered)
        self.assertIn("function second()", rendered)
        self.assertTrue(any("second failed" in warning for warning in warnings))

    def test_symbol_endpoint_failure_uses_compact_outline(self) -> None:
        body = "  let value = 1;\n" + "".join(
            f"  value += {index};\n" for index in range(2, 22)
        )
        nested = (
            "export function outer() {\n"
            + body
            + "  function inner() {\n"
            + body.replace("  ", "    ")
            + "  return inner();\n}\n  return inner();\n}\n"
            + big_js_function("after")
        )
        (self.source / "nested.js").write_text(nested, encoding="utf-8")
        (self.source / ".boxit").mkdir()
        (self.source / ".boxit" / "config.toml").write_text(
            "[pack]\ncode_mode = \"outline\"\n"
            "[ai]\nendpoint = \"http://127.0.0.1:1/v1\"\n"
            "model = \"mistral-small-latest\"\nsymbol_min_tokens = 1\n"
            "workers = 1\ncache = false\n",
            encoding="utf-8",
        )

        def run(output_name: str, symbol: bool) -> tuple[int, dict, str, int, int, str]:
            output = self.base / output_name
            stderr = io.StringIO()
            with (
                patch("boxit.ai.urlopen", side_effect=URLError("connection failed")) as mocked,
                redirect_stdout(io.StringIO()),
                redirect_stderr(stderr),
            ):
                result = main(
                    ["pack", str(self.source), "-o", str(output)]
                    + (["--symbol-summarize"] if symbol else [])
                )
            self.assertEqual(result, 0)
            root = ET.parse(output).getroot()
            entries = {entry.attrib["path"]: entry for entry in root.find("manifest")}
            tokens = sum(int(entry.attrib.get("est_tokens", "0")) for entry in root.find("manifest"))
            original = sum(
                int(entry.attrib.get("est_tokens_original", "0"))
                for entry in root.find("manifest")
            )
            content = next(
                element.find("content").text or ""
                for element in root.find("files")
                if element.attrib["path"] == "nested.js"
            )
            return tokens, entries, content, original, mocked.call_count, stderr.getvalue()

        baseline_tokens, _, _, _, baseline_calls, _ = run("baseline.txt", False)
        symbol_tokens, entries, content, original_tokens, symbol_calls, errors = run(
            "symbol.txt", True
        )
        self.assertEqual(baseline_calls, 0)
        self.assertGreater(symbol_calls, 0)
        self.assertEqual(symbol_tokens, baseline_tokens)
        self.assertLess(symbol_tokens, original_tokens // 4)
        self.assertEqual(entries["nested.js"].attrib["reason"], "symbol outline fallback")
        self.assertNotIn("value += 20", content)
        self.assertIn("export function outer() { ... }", content)
        self.assertIn("connection failed", errors)

    def test_invalid_timeout_and_oversize_fall_back_to_outline(self) -> None:
        text = big_python()
        with patch("boxit.symbols._request_json", side_effect=TimeoutError("timeout")):
            rendered, action, reason, warnings = self.render(text)
        self.assertEqual(action, "outline")
        self.assertEqual(reason, "symbol outline fallback")
        self.assertIn("...", rendered)
        self.assertTrue(warnings)

        for content in ("not json", summary_content("x" * 1000)):
            with self.subTest(content=content[:20]):
                with patch("boxit.ai.urlopen", return_value=FakeResponse(response_with_content(content))):
                    rendered, action, _, warnings = self.render(
                        text, config=AIConfig(symbol_min_tokens=20, workers=1, cache=False)
                    )
                self.assertEqual(action, "outline")
                self.assertIn("...", rendered)
                self.assertTrue(warnings)

    def test_bounded_workers(self) -> None:
        text = "\n".join(big_python(f"big_{index}") for index in range(4))
        active = 0
        maximum = 0
        calls = 0
        lock = threading.Lock()

        def fake(*args, **kwargs):
            nonlocal active, maximum, calls
            with lock:
                active += 1
                calls += 1
                maximum = max(maximum, active)
            time.sleep(0.02)
            with lock:
                active -= 1
            return response_with_content(summary_content())

        with patch("boxit.symbols._request_json", side_effect=fake):
            rendered, action, _, _ = self.render(text, config=AIConfig(symbol_min_tokens=20, workers=2))
        self.assertEqual(action, "summarized")
        self.assertEqual(calls, 4)
        self.assertLessEqual(maximum, 2)
        self.assertEqual(rendered.count("@boxit-summary"), 4)

    def test_bom_and_non_ascii_python(self) -> None:
        text = "\ufeff" + big_python().replace("value = 1", "value = 'ä'")
        with patch("boxit.symbols._request_json", side_effect=lambda *args, **kwargs: response_with_content(summary_content())):
            rendered, action, _, _ = self.render(text)
        self.assertEqual(action, "summarized")
        self.assertTrue(rendered.startswith("\ufeff"))
        self.assertIn("def big():", rendered)
        self.assertIn("@boxit-summary", rendered)

    def test_nested_python_focus_is_preserved(self) -> None:
        text = (
            "def outer():\n"
            "    if True:\n"
            "        def inner():\n"
            "            value = 1\n"
            + "".join(f"            value += {index}\n" for index in range(2, 12))
            + "            return value\n"
            "    return 1\n"
        )
        with patch("boxit.symbols._request_json", side_effect=lambda *args, **kwargs: response_with_content(summary_content())):
            rendered, action, _, _ = self.render(text)
        self.assertEqual(action, "summarized")
        self.assertIn("def outer():", rendered)
        self.assertIn("@boxit-summary", rendered)
        with patch("boxit.symbols._request_json") as request:
            focused, action, _, _ = self.render(text, focus=("inner",))
        self.assertEqual(focused, text)
        self.assertIsNone(action)
        request.assert_not_called()

    def test_js_marker_is_comment_safe_and_fallback_is_valid(self) -> None:
        text = (
            "export function big() {\n"
            "  let value = 1;\n"
            + "".join(f"  value += {index};\n" for index in range(2, 12))
            + "  return value;\n}\n"
        )
        malicious = "x */ } globalThis.pwned=true; //"
        with patch("boxit.symbols._request_json", side_effect=lambda *args, **kwargs: response_with_content(summary_content(malicious))):
            rendered, action, _, _ = self.render(text, "sample.js", AIConfig(symbol_min_tokens=1, workers=1))
        self.assertEqual(action, "summarized")
        self.assertIn("*\\/", rendered)
        self.assertEqual(rendered.count("*/"), 1)
        with patch("boxit.symbols._request_json", side_effect=TimeoutError("timeout")):
            fallback, action, _, _ = self.render(text, "sample.js", AIConfig(symbol_min_tokens=1, workers=1))
        self.assertEqual(action, "outline")
        self.assertIn("/* ... */", fallback)

    def test_symbol_cache_keys_do_not_collide(self) -> None:
        body = "value = 1; " + " ".join(f"value += {index};" for index in range(2, 12)) + " return value"
        (self.source / "a.py").write_text(f"class b:\n    def pyc(): {body}\n", encoding="utf-8")
        (self.source / "a.pyb.py").write_text(f"def c(): {body}\n", encoding="utf-8")
        output = self.base / "collision.txt"
        responses = [
            FakeResponse(response_with_content(summary_content("A"))),
            FakeResponse(response_with_content(summary_content("B"))),
        ]
        with patch("boxit.ai.urlopen", side_effect=responses) as mocked:
            pack_project(
                self.source,
                output,
                data_mode="full",
                symbol_summarize=True,
                ai_config=AIConfig(symbol_min_tokens=1, workers=1),
            )
        self.assertEqual(mocked.call_count, 2)
        root = ET.parse(output).getroot()
        contents = {
            element.attrib["path"]: element.find("content").text or ""
            for element in root.find("files")
        }
        self.assertIn('"role":"A"', contents["a.py"])
        self.assertIn('"role":"B"', contents["a.pyb.py"])

    def test_js_line_separator_falls_back_without_http(self) -> None:
        # A focused arrow after a literal Unicode line separator must stay untouched.
        text = "const x = 1;\u2028export function f() {\n  let value = 1;\n  value += 2;\n  value += 3;\n  value += 4;\n  value += 5;\n  return value;\n}\nconst g = () => {\n  let other = 1;\n  other += 2;\n  other += 3;\n  other += 4;\n  other += 5;\n  return other;\n};\n"
        with patch("boxit.symbols._request_json") as request:
            rendered, action, _, _ = self.render(text, "sample.js", AIConfig(symbol_min_tokens=1, workers=1), focus=("g",))
        self.assertEqual(rendered, text)
        self.assertIsNone(action)
        request.assert_not_called()

    def test_python_marker_cannot_break_docstring(self) -> None:
        role = 'x """; __import__("os").system("echo PWNED"); #'
        with patch("boxit.symbols._request_json", side_effect=lambda *args, **kwargs: response_with_content(summary_content(role))):
            rendered, action, _, _ = self.render(big_python(), config=AIConfig(symbol_min_tokens=1, workers=1))
        self.assertEqual(action, "summarized")
        ast.parse(rendered)

    def test_symbol_config_validation_and_custom_cache_output(self) -> None:
        config = parse_ai_config({"symbol_min_tokens": 400, "workers": 4, "cache_dir": "custom-cache"})
        self.assertEqual(config.symbol_min_tokens, 400)
        self.assertEqual(config.workers, 4)
        self.assertEqual(config.cache_dir, "custom-cache")
        for value in (
            {"workers": 0},
            {"symbol_min_tokens": -1},
            {"cache_dir": "../cache"},
            {"cache_dir": " ../cache "},
            {"cache_dir": "."},
            {"cache_dir": " . "},
            {"cache_dir": "/tmp/cache"},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_ai_config(value)
        with self.assertRaises(ValueError):
            pack_project(
                self.source,
                self.source / "custom-cache" / "out.txt",
                ai_config=AIConfig(cache_dir="custom-cache"),
            )
        with self.assertRaises(ValueError):
            pack_project(self.source, self.base / "root-cache.txt", ai_config=AIConfig(cache_dir="."))


if __name__ == "__main__":
    unittest.main()
