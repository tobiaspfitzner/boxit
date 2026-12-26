from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from boxit.ai import AIConfig
from boxit.cli import main
from boxit.languages import (
    ALL_LANGUAGE_SUFFIXES,
    clear_language_cache,
    get_parser,
    get_spec_for_path,
    installed_languages,
)
from boxit.outline import PARSE_ERROR_REASON, outline_content
from boxit.packager import pack_project
from boxit.query import calc_project, read_project_file
from boxit.symbols import extract_symbol, list_symbols, render_symbols

ALL_NINE_IDS = ("c", "cpp", "csharp", "cuda", "java", "js", "python", "rust", "ts")

LANGUAGE_SAMPLES: dict[str, tuple[str, str, str, str, tuple[str, ...], tuple[str, ...]]] = {
    "python": (
        "app.py",
        (
            "import os\n\n"
            "class Worker:\n"
            "    def run(self, value: int) -> int:\n"
            "        total = value + 1\n"
            "        total += 2\n"
            "        return total\n"
        ),
        "Worker.run",
        "total = value + 1",
        ("import os", "class Worker:", "def run(self, value: int) -> int:", "..."),
        ("total = value + 1",),
    ),
    "js": (
        "app.js",
        (
            'import { helper } from "./helper";\n'
            "export class Greeter {\n"
            "  greet(name) {\n"
            "    const msg = `hello ${name}`;\n"
            "    console.log(msg);\n"
            "    return msg;\n"
            "  }\n"
            "}\n"
            "export function run(x) {\n"
            "  const y = x + 1;\n"
            "  return y * 2;\n"
            "}\n"
        ),
        "Greeter.greet",
        "console.log(msg);",
        ('import { helper } from "./helper";', "export class Greeter { ... }", "export function run(x) { ... }"),
        ("console.log(msg);", "return y * 2;"),
    ),
    "ts": (
        "app.ts",
        (
            'import type { Config } from "./cfg";\n'
            "export interface Options { flag: boolean; }\n"
            "export class Service {\n"
            "  compute(value: number): number {\n"
            "    const out = value * 3;\n"
            "    return out + 1;\n"
            "  }\n"
            "}\n"
            "export const arrow = (n: number): number => {\n"
            "  const res = n + 10;\n"
            "  return res;\n"
            "};\n"
        ),
        "Service.compute",
        "const out = value * 3;",
        ('import type { Config } from "./cfg";', "export interface Options { ... }", "export class Service { ... }"),
        ("const out = value * 3;", "const res = n + 10;"),
    ),
    "tsx": (
        "view.tsx",
        (
            'import React from "react";\n'
            "export function Card({ title }: { title: string }) {\n"
            "  const label = title.trim();\n"
            "  return <section>{label}</section>;\n"
            "}\n"
        ),
        "Card",
        "<section>{label}</section>",
        ('import React from "react";', "export function Card({ title }: { title: string }) { ... }"),
        ("<section>{label}</section>",),
    ),
    "c": (
        "math.c",
        (
            "#include <stdio.h>\n"
            "struct Point { int x; int y; };\n"
            "int add_points(int a, int b) {\n"
            "    int sum = a + b;\n"
            "    printf(\"%d\\n\", sum);\n"
            "    return sum;\n"
            "}\n"
        ),
        "add_points",
        "int sum = a + b;",
        ("#include <stdio.h>", "int add_points(int a, int b) { ... }"),
        ("int sum = a + b;", "printf"),
    ),
    "cpp": (
        "vec.cpp",
        (
            "#include <vector>\n"
            "namespace math {\n"
            "template <typename T>\n"
            "class Vec {\n"
            "public:\n"
            "    T norm(T value) const {\n"
            "        T doubled = value * value;\n"
            "        return doubled;\n"
            "    }\n"
            "};\n"
            "}\n"
        ),
        "math::Vec::norm",
        "T doubled = value * value;",
        ("#include <vector>", "namespace math", "template <typename T>", "class Vec", "T norm(T value) const { ... }"),
        ("T doubled = value * value;",),
    ),
    "cuda": (
        "kernel.cu",
        (
            "#include <cuda_runtime.h>\n"
            "__global__ void saxpy(int n, float a, float *x, float *y) {\n"
            "    int i = blockIdx.x * blockDim.x + threadIdx.x;\n"
            "    if (i < n) y[i] = a * x[i] + y[i];\n"
            "}\n"
            "void launch(int n, float a, float *x, float *y) {\n"
            "    saxpy<<<(n + 255) / 256, 256>>>(n, a, x, y);\n"
            "}\n"
        ),
        "saxpy",
        "blockIdx.x * blockDim.x",
        ("#include <cuda_runtime.h>", "__global__ void saxpy(int n, float a, float *x, float *y) { ... }", "void launch(int n, float a, float *x, float *y) { ... }"),
        ("blockIdx.x", "<<<"),
    ),
    "rust": (
        "lib.rs",
        (
            "use std::fmt;\n"
            "pub struct Counter { value: i32 }\n"
            "impl Counter {\n"
            "    pub fn increment(&mut self, delta: i32) -> i32 {\n"
            "        self.value += delta;\n"
            "        self.value\n"
            "    }\n"
            "}\n"
        ),
        "impl Counter::increment",
        "self.value += delta;",
        ("use std::fmt;", "pub struct Counter", "impl Counter", "pub fn increment(&mut self, delta: i32) -> i32 { ... }"),
        ("self.value += delta;",),
    ),
    "java": (
        "App.java",
        (
            "package demo;\n"
            "import java.util.List;\n"
            "public class App {\n"
            "    public int compute(int value) {\n"
            "        int step = value * 2;\n"
            "        return step + 1;\n"
            "    }\n"
            "}\n"
        ),
        "App.compute",
        "int step = value * 2;",
        ("package demo;", "import java.util.List;", "public class App", "public int compute(int value) { ... }"),
        ("int step = value * 2;",),
    ),
    "csharp": (
        "App.cs",
        (
            "using System;\n"
            "namespace Demo {\n"
            "    public class App {\n"
            "        public int Run(int value) {\n"
            "            var doubled = value * 2;\n"
            "            return doubled + 1;\n"
            "        }\n"
            "    }\n"
            "}\n"
        ),
        "Demo.App.Run",
        "var doubled = value * 2;",
        ("using System;", "namespace Demo", "public class App", "public int Run(int value) { ... }"),
        ("var doubled = value * 2;",),
    ),
}


class V08TreeSitterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.source = self.base / "project"
        self.source.mkdir()
        self.output = self.base / "out.txt"

    def tearDown(self) -> None:
        clear_language_cache()
        self.temporary.cleanup()

    def write(self, relative: str, content: str) -> Path:
        path = self.source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                result = main(argv)
            except SystemExit as exc:
                result = exc.code if isinstance(exc.code, int) else 1
        return result, stdout.getvalue(), stderr.getvalue()

    def test_installed_languages_and_suffix_registry(self) -> None:
        clear_language_cache()
        langs = installed_languages()
        self.assertEqual(langs, sorted(ALL_NINE_IDS))
        for suffix in (
            ".py", ".js", ".mjs", ".cjs", ".jsx",
            ".ts", ".tsx", ".mts", ".cts",
            ".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh",
            ".cu", ".cuh", ".rs", ".java", ".cs",
        ):
            self.assertIn(suffix, ALL_LANGUAGE_SUFFIXES)
            self.assertIsNotNone(get_spec_for_path(Path(f"file{suffix}")))
        self.assertIsNone(get_spec_for_path(Path("notes.md")))

    def test_all_nine_languages_outline_and_symbols(self) -> None:
        for key, (filename, source, symbol_name, body_fragment, required, forbidden) in LANGUAGE_SAMPLES.items():
            with self.subTest(language=key):
                path = Path(filename)
                action, outlined, reason = outline_content(path, source)
                self.assertEqual(action, "outline", reason)
                for text in required:
                    self.assertIn(text, outlined)
                for text in forbidden:
                    self.assertNotIn(text, outlined)

                listed = list_symbols(path, source)
                names = [str(item["name"]) for item in listed]
                self.assertIn(symbol_name, names)

                extracted = extract_symbol(path, source, symbol_name)
                self.assertIsNotNone(extracted)
                self.assertIn(body_fragment, str(extracted["source"]))

                short = symbol_name.rsplit(".", 1)[-1].rsplit("::", 1)[-1]
                by_short = extract_symbol(path, source, short)
                self.assertIsNotNone(by_short)
                self.assertEqual(by_short["name"], symbol_name)

    def test_bom_and_multibyte_utf8_offsets_are_exact(self) -> None:
        cpp_src = (
            "\ufeff#include <string>\n"
            "// Grüße 🚀 äöü\n"
            "namespace demo {\n"
            "std::string greet(const std::string& name) {\n"
            '    std::string prefix = "Grüße 🎉 ";\n'
            "    return prefix + name;\n"
            "}\n"
            "int measure(int x) {\n"
            "    int val = x * 2;\n"
            "    return val + 1;\n"
            "}\n"
            "}\n"
        )
        path = self.write("utf8.cpp", cpp_src)
        action, outlined, reason = outline_content(path, cpp_src)
        self.assertEqual(action, "outline", reason)
        self.assertIn("std::string greet(const std::string& name) { ... }", outlined)
        self.assertIn("int measure(int x) { ... }", outlined)
        self.assertNotIn("return prefix + name", outlined)

        syms = list_symbols(path, cpp_src)
        self.assertIn("demo::greet", [s["name"] for s in syms])
        self.assertIn("demo::measure", [s["name"] for s in syms])

        measure = extract_symbol(path, cpp_src, "measure")
        self.assertIsNotNone(measure)
        self.assertEqual(
            measure["source"],
            "int measure(int x) {\n    int val = x * 2;\n    return val + 1;\n}",
        )

        # Ensure symbol summarization slices multi-byte UTF-8 accurately too
        with patch("boxit.symbols._request_json") as mocked:
            rendered, sym_action, _, warnings = render_symbols(
                path,
                cpp_src,
                AIConfig(symbol_min_tokens=100, workers=1, cache=False),
                ("measure",),
                self.source / ".boxit" / "cache",
                self.source,
            )
        mocked.assert_not_called()
        self.assertEqual(warnings, [])
        self.assertEqual(sym_action, "outline")
        self.assertIn("int val = x * 2;", rendered)
        self.assertTrue(rendered.startswith("\ufeff"))

    def test_syntax_errors_do_not_crash(self) -> None:
        broken_files = {
            "broken.py": "def broken(:\n    pass\n",
            "broken.js": "export function broken( {\n",
            "broken.cpp": "int broken( { return ;\n",
            "broken.rs": "fn broken( -> { }\n",
            "broken.java": "class Broken { void f( {}\n",
            "broken.cs": "namespace X { class Y { void M( { } }\n",
        }
        for name, src in broken_files.items():
            with self.subTest(file=name):
                action, content, reason = outline_content(Path(name), src)
                self.assertEqual(action, "included")
                self.assertEqual(content, src)
                self.assertEqual(reason, PARSE_ERROR_REASON)

    def test_missing_grammar_graceful_fallback_and_deduplicated_hint(self) -> None:
        cpp_one = "#include <iostream>\nint alpha(int x) {\n    int r = x + 1;\n    return r;\n}\n"
        cpp_two = "#include <iostream>\nint beta(int x) {\n    int r = x + 2;\n    return r;\n}\n"
        self.write("one.cpp", cpp_one)
        self.write("two.cpp", cpp_two)

        with patch.dict(sys.modules, {"tree_sitter_cpp": None}):
            clear_language_cache()
            parser, spec, hint = get_parser(Path("one.cpp"))
            self.assertIsNone(parser)
            self.assertIsNotNone(spec)
            self.assertIsNotNone(hint)
            self.assertIn("hint:", hint)
            self.assertIn("uv tool install '.[cpp]'", hint)

            # 1) outline_content falls back to full text without crashing
            action, content, reason = outline_content(Path("one.cpp"), cpp_one)
            self.assertEqual(action, "included")
            self.assertEqual(content, cpp_one)
            self.assertEqual(reason, hint)

            # 2) pack_project includes full text and deduplicates the missing hint to 1x
            warnings = pack_project(self.source, self.output, code_mode="outline")
            hints = [w for w in warnings if w.startswith("hint:")]
            self.assertEqual(len(hints), 1)
            self.assertEqual(hints[0], hint)
            root = ET.parse(self.output).getroot()
            entries = {e.attrib["path"]: e for e in root.find("manifest")}
            self.assertEqual(entries["one.cpp"].attrib["action"], "included")
            self.assertEqual(entries["two.cpp"].attrib["action"], "included")

            # 3) calc_project works cleanly without crashing
            calc = calc_project(self.source)
            self.assertEqual(calc["full"]["file_count"], 2)
            self.assertEqual(calc["compact"]["warnings"], [hint])

            # 4) read_project_file in auto mode falls back to full + hint warning
            read_res = read_project_file(self.source, "one.cpp", mode="auto")
            self.assertEqual(read_res["mode"], "full")
            self.assertEqual(read_res["content"], cpp_one)
            self.assertEqual(read_res["warnings"], [hint])

            # 5) boxit --version reports `none` if all grammars are missing
            with patch.dict(
                sys.modules,
                {
                    "tree_sitter_python": None,
                    "tree_sitter_javascript": None,
                    "tree_sitter_typescript": None,
                    "tree_sitter_c": None,
                    "tree_sitter_cpp": None,
                    "tree_sitter_cuda": None,
                    "tree_sitter_rust": None,
                    "tree_sitter_java": None,
                    "tree_sitter_c_sharp": None,
                },
            ):
                clear_language_cache()
                code, stdout, stderr = self.run_cli(["--version"])
                self.assertEqual(code, 0)
                self.assertEqual(stdout.strip(), "boxit 0.8.0 (languages: none)")
                self.assertEqual(stderr, "")

    def test_cli_version_compact_and_read_across_new_languages(self) -> None:
        code, stdout, stderr = self.run_cli(["--version"])
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertIn("boxit 0.8.0 (languages:", stdout)
        for lang_id in ALL_NINE_IDS:
            self.assertIn(lang_id, stdout)

        for key in ("cpp", "cuda", "rust", "java", "csharp"):
            filename, source, _, _, _, _ = LANGUAGE_SAMPLES[key]
            self.write(filename, source)

        code, stdout, stderr = self.run_cli(
            ["compact", str(self.source), "-o", str(self.output)]
        )
        self.assertEqual(code, 0, stderr)
        root = ET.parse(self.output).getroot()
        entries = {e.attrib["path"]: e for e in root.find("manifest")}
        for key in ("cpp", "cuda", "rust", "java", "csharp"):
            filename = LANGUAGE_SAMPLES[key][0]
            self.assertEqual(entries[filename].attrib["action"], "outline", filename)

            sym_name = LANGUAGE_SAMPLES[key][2]
            body_fragment = LANGUAGE_SAMPLES[key][3]
            r_code, r_out, r_err = self.run_cli(
                ["read", filename, sym_name, "--root", str(self.source), "--json"]
            )
            self.assertEqual(r_code, 0, r_err)
            payload = json.loads(r_out)
            self.assertEqual(payload["mode"], "symbol")
            self.assertEqual(payload["symbol"], sym_name)
            self.assertIn(body_fragment, payload["content"])

    def test_cpp_local_macro_error_outlines_surrounding_functions(self) -> None:
        source = (
            "#include <iostream>\n\n"
            "int valid_before(int x) {\n"
            "    int a = x * 2;\n"
            "    int b = a + 3;\n"
            "    return b;\n"
            "}\n\n"
            "SOME_WEIRD_MACRO(a, b, { unclosed )\n\n"
            "int valid_after(int y) {\n"
            "    int c = y * 3;\n"
            "    int d = c + 4;\n"
            "    return d;\n"
            "}\n"
        )
        action, outlined, reason = outline_content(Path("mixed.cpp"), source)
        self.assertEqual(action, "outline", reason)
        self.assertIn("#include <iostream>", outlined)
        self.assertIn("int valid_before(int x) { ... }", outlined)
        self.assertIn("int valid_after(int y) { ... }", outlined)
        self.assertNotIn("int b = a + 3;", outlined)
        self.assertNotIn("int d = c + 4;", outlined)

    def test_headers_with_guards_preproc_and_cuda_ifdef_are_outlined(self) -> None:
        c_header = (
            "#ifndef C_GUARD_H\n"
            "#define C_GUARD_H\n"
            "#include <stdint.h>\n"
            "#ifdef __cplusplus\n"
            'extern "C" {\n'
            "#endif\n"
            "MY_API int api_call(int a, int b) {\n"
            "    int c = a + b;\n"
            "    return c * 2;\n"
            "}\n"
            "static inline int fast_add(int x, int y) {\n"
            "    int sum = x + y;\n"
            "    return sum;\n"
            "}\n"
            "#ifdef __cplusplus\n"
            "}\n"
            "#endif\n"
            "#endif\n"
        )
        action_h, outlined_h, reason_h = outline_content(Path("api.h"), c_header)
        self.assertEqual(action_h, "outline", reason_h)
        self.assertIn("#include <stdint.h>", outlined_h)
        self.assertIn("api_call(int a, int b) { ... }", outlined_h)
        self.assertIn("static inline int fast_add(int x, int y) { ... }", outlined_h)
        self.assertNotIn("int c = a + b;", outlined_h)
        self.assertNotIn("int sum = x + y;", outlined_h)

        hpp_header = (
            "#ifndef GUARD_HPP\n"
            "#define GUARD_HPP\n"
            "#include <vector>\n"
            "namespace {\n"
            "inline int anon_helper(int x) {\n"
            "    int doubled = x * 2;\n"
            "    return doubled + 1;\n"
            "}\n"
            "}\n"
            'extern "C" {\n'
            "int bridge_fn(int a) {\n"
            "    int res = a + 10;\n"
            "    return res;\n"
            "}\n"
            "}\n"
            "template <typename T>\n"
            "inline T clamp_val(T val) {\n"
            "    if (val < 0) return 0;\n"
            "    return val;\n"
            "}\n"
            "#endif\n"
        )
        action_hpp, outlined_hpp, reason_hpp = outline_content(Path("guard.hpp"), hpp_header)
        self.assertEqual(action_hpp, "outline", reason_hpp)
        self.assertIn("#include <vector>", outlined_hpp)
        self.assertIn("namespace {", outlined_hpp)
        self.assertIn("inline int anon_helper(int x) { ... }", outlined_hpp)
        self.assertIn("int bridge_fn(int a) { ... }", outlined_hpp)
        self.assertIn("inline T clamp_val(T val) { ... }", outlined_hpp)
        self.assertNotIn("int doubled = x * 2;", outlined_hpp)
        self.assertNotIn("int res = a + 10;", outlined_hpp)
        self.assertNotIn("if (val < 0) return 0;", outlined_hpp)

        cu_source = (
            "#include <cuda_runtime.h>\n"
            "#ifdef __CUDA_ARCH__\n"
            "__global__ void saxpy_gpu(int n, float a, float *x, float *y) {\n"
            "    int i = blockIdx.x * blockDim.x + threadIdx.x;\n"
            "    if (i < n) y[i] = a * x[i] + y[i];\n"
            "}\n"
            "#elif defined(USE_FALLBACK)\n"
            "void saxpy_alt(int n, float a, float *x, float *y) {\n"
            "    for (int i = 0; i < n; ++i) y[i] = a * x[i] + y[i];\n"
            "}\n"
            "#else\n"
            "void saxpy_cpu(int n, float a, float *x, float *y) {\n"
            "    for (int i = 0; i < n; ++i) y[i] = a * x[i] + y[i];\n"
            "}\n"
            "#endif\n"
        )
        action_cu, outlined_cu, reason_cu = outline_content(Path("saxpy.cu"), cu_source)
        self.assertEqual(action_cu, "outline", reason_cu)
        self.assertIn("__global__ void saxpy_gpu(int n, float a, float *x, float *y) { ... }", outlined_cu)
        self.assertIn("void saxpy_alt(int n, float a, float *x, float *y) { ... }", outlined_cu)
        self.assertIn("void saxpy_cpu(int n, float a, float *x, float *y) { ... }", outlined_cu)
        self.assertNotIn("blockIdx.x", outlined_cu)
        self.assertNotIn("for (int i = 0;", outlined_cu)

    def test_high_error_ratio_garbage_falls_back_to_full(self) -> None:
        garbage = (
            "} } } { { { ??? @@@ ### $$$ ^^^ &&&\n" * 6
            + "int survivor(int x) {\n"
            "    int y = x + 1;\n"
            "    return y;\n"
            "}\n"
        )
        action, content, reason = outline_content(Path("garbage.cpp"), garbage)
        self.assertEqual(action, "included")
        self.assertEqual(content, garbage)
        self.assertEqual(reason, PARSE_ERROR_REASON)


if __name__ == "__main__":
    unittest.main()
