from __future__ import annotations

import ast
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from xml.etree import ElementTree as ET

from boxit.cli import main
from boxit.config import load_config
from boxit.outline import outline_content
from boxit.packager import pack_project


class Issue2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.source = self.base / "project"
        self.source.mkdir()
        self.output = self.base / "out.txt"

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write(self, relative: str, content: str) -> None:
        path = self.source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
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

    def test_python_ast_outline(self) -> None:
        source = '''import os
from typing import Optional

@decorator
class Example(Base):
    @dec
    async def method(self, value: int) -> str:
        """First doc line
        second line
        """
        print(value)
        return str(value)

def func(x: Optional[int]) -> None:
    print(x)
'''
        action, content, reason = outline_content(Path("example.py"), source)

        self.assertEqual(action, "outline")
        self.assertIn("import os", content)
        self.assertIn("class Example(Base)", content)
        self.assertIn("async def method(self, value: int) -> str", content)
        self.assertIn("def func(x: Optional[int]) -> None", content)
        self.assertIn("@decorator", content)
        self.assertIn("@dec", content)
        self.assertIn("First doc line", content)
        self.assertIn("...", content)
        self.assertNotIn("print(value)", content)
        self.assertNotIn("second line", content)
        self.assertNotIn("return str(value)", content)
        self.assertTrue(reason)

    def test_python_parse_error_falls_back(self) -> None:
        source = "def broken(\n"
        action, content, reason = outline_content(Path("broken.py"), source)
        self.assertEqual(action, "included")
        self.assertEqual(content, source)
        self.assertIn("parse failed", reason)

    def test_small_outline_falls_back(self) -> None:
        source = "def f(): pass\n"
        action, content, reason = outline_content(Path("small.py"), source)
        self.assertEqual(action, "included")
        self.assertEqual(content, source)
        self.assertIn("fallback to full", reason)

    def test_js_ts_outline_constructs(self) -> None:
        source = '''import { thing } from "./thing";
export const arrow = (value: number): number => {
  const result = value * 2;
  return result;
};
export class Example {
  method() {
    return 1;
  }
}
export function fun(a: string): void {
  console.log(a);
}
export interface Options {
  name: string;
}
export type ID = string;
'''
        action, content, reason = outline_content(Path("example.ts"), source)

        self.assertEqual(action, "outline")
        self.assertIn('import { thing } from "./thing";', content)
        self.assertIn("export const arrow = (value: number): number => { ... }", content)
        self.assertIn("export class Example { ... }", content)
        self.assertIn("export function fun(a: string): void { ... }", content)
        self.assertIn("export interface Options { ... }", content)
        self.assertIn("export type ID = ...;", content)
        self.assertNotIn("const result", content)
        self.assertNotIn("console.log", content)
        self.assertNotIn("return 1", content)
        self.assertNotIn("name: string", content)
        self.assertTrue(reason)

    def test_all_requested_js_ts_suffixes(self) -> None:
        for suffix in (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"):
            with self.subTest(suffix=suffix):
                source = "export function fun() {\n  console.log('body');\n}\n"
                action, content, _ = outline_content(Path(f"example{suffix}"), source)
                self.assertEqual(action, "outline")
                self.assertIn("export function fun() { ... }", content)
                self.assertNotIn("console.log", content)

    def test_function_signature_does_not_consume_next_declaration(self) -> None:
        source = "export function signature(): void\nexport class Next {\n  method() { return 1; }\n}\n"
        action, content, _ = outline_content(Path("example.ts"), source)
        self.assertEqual(action, "outline")
        self.assertIn("export function signature(): void", content)
        self.assertIn("export class Next { ... }", content)
        self.assertNotIn("return 1", content)

    def test_function_body_on_next_line(self) -> None:
        source = "export function fun() {\n  console.log('body');\n}\n"
        action, content, _ = outline_content(Path("example.js"), source)
        self.assertEqual(action, "outline")
        self.assertIn("export function fun() { ... }", content)
        self.assertNotIn("console.log", content)

    def test_js_parse_error_falls_back(self) -> None:
        source = "export function broken( {\n"
        action, content, reason = outline_content(Path("broken.js"), source)
        self.assertEqual(action, "included")
        self.assertEqual(content, source)
        self.assertIn("parse failed", reason)

    def test_jsx_runtime_is_skipped(self) -> None:
        source = "export const View = () => {\n  return <div>body</div>;\n};\n"
        action, content, reason = outline_content(Path("view.tsx"), source)
        self.assertEqual(action, "outline")
        self.assertIn("export const View = () => { ... }", content)
        self.assertNotIn("<div>", content)
        self.assertTrue(reason)

    def test_compact_forces_outline_and_auto_uses_config(self) -> None:
        source = '''def long_function(value: int) -> int:
    """Document the function."""
    result = value + 1
    print(result)
    return result
'''
        self.write("example.py", source)
        self.write(".boxit/config.toml", '[pack]\ncode_mode = "outline"\n')

        result, _, _ = self.run_cli(["compact", str(self.source), "-o", str(self.output)])
        self.assertEqual(result, 0)
        self.assertEqual(self.action("example.py"), "outline")

        full_output = self.base / "full.txt"
        self.write(".boxit/config.toml", '[pack]\ncode_mode = "full"\n')
        result, _, _ = self.run_cli(
            [str(self.source), "-o", str(full_output)]
        )
        self.assertEqual(result, 0)
        self.assertEqual(self.action("example.py", full_output), "included")
        self.assertEqual(self.content("example.py", full_output), source)

        outline_output = self.base / "outline.txt"
        result, _, _ = self.run_cli(
            ["compact", str(self.source), "-o", str(outline_output)]
        )
        self.assertEqual(result, 0)
        self.assertEqual(self.action("example.py", outline_output), "outline")

    def test_other_text_and_json_are_unchanged(self) -> None:
        self.write("notes.md", "# Heading\n\nBody text\n")
        self.write(
            "data.json",
            json.dumps([{"padding": "x" * 500, "i": index} for index in range(2)]),
        )

        pack_project(self.source, self.output, code_mode="outline", sample_size=1)

        self.assertEqual(self.action("notes.md"), "included")
        self.assertEqual(self.content("notes.md"), "# Heading\n\nBody text\n")
        self.assertEqual(self.action("data.json"), "sampled")

    def test_mts_and_cts_are_outlined(self) -> None:
        sources = {}
        for suffix in (".mts", ".cts"):
            source = "export function longFunction() {\n  const result = 1 + 2 + 3 + 4 + 5 + 6 + 7 + 8;\n  return result;\n}\n"
            sources[suffix] = source
            self.write(f"file{suffix}", source)

        pack_project(self.source, self.output, code_mode="outline")

        for suffix in sources:
            self.assertEqual(self.action(f"file{suffix}"), "outline")
            content = self.content(f"file{suffix}") or ""
            self.assertIn("export function longFunction() { ... }", content)
            self.assertNotIn("const result", content)

    def test_multiple_declarators_are_tolerated(self) -> None:
        sources = [
            "export const a = () => { return 1; }, b = () => { return 2; };\n",
            "const a = 1\n, b = 2;\nexport function f() {}\n",
        ]
        for source in sources:
            with self.subTest(source=source):
                _, content, reason = outline_content(Path("example.js"), source)
                self.assertNotIn("parse failed", reason or "")
                self.assertTrue(content)

    def test_multiline_arrow_is_outlined(self) -> None:
        source = "const before = 1;\nconst f =\n  (x) => {\n    return x;\n  };\nexport function other() {\n  console.log('body');\n}\n"
        action, content, reason = outline_content(Path("example.js"), source)
        self.assertEqual(action, "outline")
        self.assertIn("(x) => { ... }", content)
        self.assertNotIn("return x", content)
        self.assertTrue(reason)

    def test_nested_export_is_skipped(self) -> None:
        source = "if (condition) {\n  export function hidden() { return 1; }\n}\nexport function visible() {\n  console.log('body');\n}\n"
        action, content, reason = outline_content(Path("example.js"), source)
        self.assertEqual(action, "outline")
        self.assertIn("export function visible() { ... }", content)
        self.assertNotIn("hidden", content)
        self.assertTrue(reason)

    def test_namespace_is_skipped(self) -> None:
        source = "namespace Foo {\n  export function hidden() {}\n}\nexport function visible() {\n  console.log('body');\n}\n"
        action, content, reason = outline_content(Path("example.ts"), source)
        self.assertEqual(action, "outline")
        self.assertIn("export function visible() { ... }", content)
        self.assertNotIn("hidden", content)
        self.assertTrue(reason)

    def test_plain_variable_is_skipped(self) -> None:
        source = "const value = 1;\nexport function visible() {\n  console.log('body');\n}\n"
        action, content, reason = outline_content(Path("example.js"), source)
        self.assertEqual(action, "outline")
        self.assertIn("export function visible() { ... }", content)
        self.assertNotIn("const value", content)
        self.assertTrue(reason)

    def test_default_export_expression_is_preserved(self) -> None:
        source = "export default defineConfig({ foo: true });\nexport function fun() {\n  console.log('body');\n}\n"
        action, content, reason = outline_content(Path("example.js"), source)
        self.assertEqual(action, "outline")
        self.assertIn("export default defineConfig({ foo: true });", content)
        self.assertIn("export function fun() { ... }", content)
        self.assertNotIn("console.log", content)
        self.assertTrue(reason)

    def test_generic_type_default(self) -> None:
        source = "export type Foo<T = string> = T;\nexport function fun() {\n  console.log('body');\n}\n"
        action, content, _ = outline_content(Path("example.ts"), source)
        self.assertEqual(action, "outline")
        self.assertIn("export type Foo<T = string> = ...;", content)
        self.assertNotIn("console.log", content)

    def test_multiline_imports_are_preserved(self) -> None:
        sources = [
            'import thing\nfrom "./thing";\nexport function fun() {\n  console.log("body");\n}\n',
            'import thing\nfrom\n"./thing";\nexport function fun() {\n  console.log("body");\n}\n',
            'import thing,\n{ foo } from "./thing";\nexport function fun() {\n  console.log("body");\n}\n',
            'export {\n  foo\n} from "./thing";\nexport function fun() {\n  console.log("body");\n}\n',
            'import\nthing\nfrom\n"./thing";\nexport function fun() {\n  console.log("body");\n}\n',
            'export * as\nfoo from "./thing";\nexport function fun() {\n  console.log("body");\n}\n',
        ]
        for source in sources:
            with self.subTest(source=source):
                action, content, reason = outline_content(Path("example.js"), source)
                self.assertEqual(action, "outline")
                self.assertIn("export function fun() { ... }", content)
                self.assertIn("from", content)
                self.assertIn("./thing", content)
                self.assertNotIn("console.log", content)
                self.assertNotIn("parse failed", reason or "")

    def test_conditional_python_import_falls_back(self) -> None:
        source = "if True:\n    import os\n\ndef fun() -> None:\n    print('body')\n"
        action, content, reason = outline_content(Path("example.py"), source)
        self.assertEqual(action, "included")
        self.assertEqual(content, source)
        self.assertIn("unsupported Python structure", reason)

    def test_local_python_import_is_removed_with_body(self) -> None:
        source = "def fun() -> None:\n    import os\n    print('body')\n"
        action, content, _ = outline_content(Path("example.py"), source)
        self.assertEqual(action, "outline")
        self.assertNotIn("import os", content)
        self.assertNotIn("print('body')", content)

    def test_manifest_outline_metadata(self) -> None:
        source = "def long_function() -> int:\n    result = 1 + 2 + 3 + 4 + 5\n    print(result)\n    return result\n"
        self.write("example.py", source)
        self.write("small.py", "def f(): pass\n")

        pack_project(self.source, self.output, code_mode="outline")

        entry = self.entries()["example.py"]
        content = self.content("example.py") or ""
        self.assertEqual(entry.attrib["action"], "outline")
        self.assertTrue(entry.attrib["reason"])
        self.assertEqual(int(entry.attrib["est_tokens"]), (len(content) + 3) // 4)
        self.assertEqual(int(entry.attrib["est_tokens_original"]), (len(source) + 3) // 4)
        small = self.entries()["small.py"]
        self.assertEqual(small.attrib["action"], "included")
        self.assertEqual(small.attrib["est_tokens"], small.attrib["est_tokens_original"])

    def test_long_division_chain(self) -> None:
        source = "const result = " + " / ".join(["value"] * 2000) + ";\n"
        action, content, _ = outline_content(Path("example.js"), source)
        self.assertEqual(action, "included")
        self.assertEqual(content, source)

    @unittest.skipUnless(hasattr(ast, "TypeAlias"), "requires Python 3.12+")
    def test_python_type_alias_is_preserved(self) -> None:
        source = "type Alias = int\n\ndef long_function() -> int:\n    result = 1 + 2 + 3 + 4 + 5\n    print(result)\n    return result\n"
        action, content, _ = outline_content(Path("example.py"), source)
        self.assertEqual(action, "outline")
        self.assertIn("type Alias = int", content)
        self.assertNotIn("print(result)", content)

    def test_repeated_jsx_like_tokens_are_linear(self) -> None:
        source = "x <T> " * 2000
        action, content, _ = outline_content(Path("example.tsx"), source)
        self.assertEqual(action, "included")
        self.assertEqual(content, source)

    def test_invalid_code_mode_is_rejected(self) -> None:
        self.write(".boxit/config.toml", '[pack]\ncode_mode = "invalid"\n')
        with self.assertRaises(ValueError):
            load_config(self.source)
        with self.assertRaises(ValueError):
            pack_project(self.source, self.output, code_mode="invalid")


if __name__ == "__main__":
    unittest.main()
