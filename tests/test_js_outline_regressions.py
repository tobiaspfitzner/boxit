from __future__ import annotations

import unittest
from pathlib import Path
from time import perf_counter

from boxit.outline import outline_content


class JSOutlineRegressionTests(unittest.TestCase):
    def assert_outline(self, name: str, source: str, required=(), forbidden=()) -> str:
        action, content, reason = outline_content(Path(name), source)
        self.assertEqual(action, "outline", reason)
        for text in required:
            self.assertIn(text, content)
        for text in forbidden:
            self.assertNotIn(text, content)
        return content

    def test_large_masked_literals_are_linear_and_keep_following_declarations(self) -> None:
        lines = "\n".join("x" * 70 for _ in range(3000))
        sources = {
            "template": "export const BIG_CSS = `\n" + lines + "\n`;\nexport function after() { return 1; }\n",
            "comment": "export const BIG_CSS = 1 /*\n" + lines + "\n*/ + 2;\nexport function after() { return 1; }\n",
        }
        for kind, source in sources.items():
            with self.subTest(kind=kind):
                started = perf_counter()
                action, content, reason = outline_content(Path(f"large-{kind}.js"), source)
                elapsed = perf_counter() - started
                self.assertEqual(action, "outline", reason)
                self.assertIn("export const BIG_CSS = ...;", content)
                self.assertIn("export function after() { ... }", content)
                self.assertNotIn(lines[:100], content)
                self.assertLess(elapsed, 0.5, f"{kind} outline took {elapsed:.3f}s")

    def test_block_comment_newlines_do_not_end_export_statement(self) -> None:
        sources = [
            'export { foo /*\n comment\n*/, bar } from "./x";\nexport function after() { return 1; }\n',
            'export { foo } /*\n comment\n*/;\nexport function after() { return 1; }\n',
        ]
        for source in sources:
            with self.subTest(source=source):
                self.assert_outline(
                    "export-comment.js",
                    source,
                    required=("export { foo", "export function after() { ... }"),
                )

    def test_newline_after_keyword_keeps_declaration(self) -> None:
        source = 'const\nfoo = () => 1;\nexport function after() { return 1; }\n'
        self.assert_outline(
            "first-word.js",
            source,
            required=("const\nfoo = () => ...;", "export function after() { ... }"),
        )

    def test_shebang_is_preserved(self) -> None:
        source = '#!/usr/bin/env "node" [x] { weird }\nexport function fun() {\n  console.log("body");\n}\n'
        self.assert_outline(
            "cli.js",
            source,
            required=("#!/usr/bin/env", "export function fun() { ... }"),
            forbidden=("console.log",),
        )

    def test_multiline_import_export_and_type_list(self) -> None:
        source = (
            'import thing\nfrom "./thing"\n'
            'export {\n  foo\n} from "./other"\n'
            'export type {\n  Foo\n} from "./types";\n'
            'export function fun() {\n  console.log("body");\n}\n'
        )
        self.assert_outline(
            "imports.ts",
            source,
            required=("import thing", "export {", "export type {", "export function fun() { ... }"),
            forbidden=("console.log",),
        )

    def test_regex_literals_escapes_classes_and_division(self) -> None:
        source = r'''export function fun() {
  const doubleQuote = /"/g;
  const singleQuote = /'"/g;
  const braces = /\{[^}]*\}/g;
  const escaped = /\/[}\]]/gi;
  return "x".replace(/"/g, '').replace(/'/g, '').replace(/\{[^}]*\}/g, '').replace(escaped, '');
}
if (ok) /}/.test(value);
const division = foo(1) / 2 / 3;
'''
        self.assert_outline(
            "regex.js",
            source,
            required=("export function fun() { ... }",),
            forbidden=("replace(", "const doubleQuote", "const division"),
        )

    def test_nested_template_expressions(self) -> None:
        source = '''export const value = `raw ${foo({text: "}"})} ${`nested ${bar}`}`;
export function fun() {
  console.log("body");
}
'''
        self.assert_outline(
            "template.js",
            source,
            required=("export const value = ...;", "export function fun() { ... }"),
            forbidden=("nested", "console.log"),
        )

    def test_top_level_runtime_statements_are_skipped(self) -> None:
        source = '''if (condition) { console.log("if"); }
(() => { registerChart({ value: 1 }); })();
registerChart({});
test("example", () => { console.log("test"); });
export function fun() { console.log("body"); }
export interface Options { name: string; }
export type ID = string;
'''
        self.assert_outline(
            "runtime.js",
            source,
            required=("export function fun() { ... }", "export interface Options { ... }", "export type ID = ...;"),
            forbidden=("registerChart", "test(", "console.log"),
        )

    def test_exported_data_and_arrow_variants(self) -> None:
        source = '''export const D = { nested: { value: 1 } };
export let count = 1;
export var label = "x";
export const arrow = (value: number): number => {
  return value * 2;
};
export const expression = (value: number) => value + 1;
export function fun() { console.log("body"); }
'''
        self.assert_outline(
            "data.ts",
            source,
            required=(
                "export const D = ...;",
                "export let count = ...;",
                "export var label = ...;",
                "export const arrow = (value: number): number => { ... }",
                "export const expression = (value: number) => ...;",
                "export function fun() { ... }",
            ),
            forbidden=("return value", "console.log"),
        )

    def test_typescript_declaration_file(self) -> None:
        source = '''export interface Options { name: string; }
export type ID = string;
export declare const value: number;
export declare function make(): string;
export declare abstract class Box { value: string; }
'''
        self.assert_outline(
            "types.d.ts",
            source,
            required=(
                "export interface Options { ... }",
                "export type ID = ...;",
                "export declare const value: number;",
                "export declare function make(): string;",
                "export declare abstract class Box { ... }",
            ),
        )

    def test_real_lexer_errors_still_fall_back(self) -> None:
        sources = {
            "string.js": 'export function f() { const x = "unterminated; }\n',
            "template.js": 'export const x = `unterminated ${foo};\n',
            "regex.js": 'export const x = /unterminated\n;\n',
            "comment.js": '/* unterminated\nexport function f() {}\n',
            "brackets.js": 'export function broken( {\n',
        }
        for name, source in sources.items():
            with self.subTest(name=name):
                action, content, reason = outline_content(Path(name), source)
                self.assertEqual(action, "included")
                self.assertEqual(content, source)
                self.assertIn("parse failed", reason or "")

    def test_zero_declarations_and_not_shorter_fall_back(self) -> None:
        action, content, reason = outline_content(Path("empty.js"), 'console.log("x");\n')
        self.assertEqual(action, "included")
        self.assertEqual(content, 'console.log("x");\n')
        self.assertIn("no supported outline declarations", reason or "")

        source = "export function f() {}\n"
        action, content, reason = outline_content(Path("small.js"), source)
        self.assertEqual(action, "included")
        self.assertEqual(content, source)
        self.assertIn("larger than or equal", reason or "")

    def test_shebang_only_is_not_a_declaration(self) -> None:
        source = '#!/usr/bin/env node\nconsole.log("x");\n'
        action, content, reason = outline_content(Path("cli.js"), source)
        self.assertEqual(action, "included")
        self.assertEqual(content, source)
        self.assertIn("no supported outline declarations", reason or "")

    def test_regex_context_does_not_create_phantom_declarations(self) -> None:
        sources = [
            'export default /}/.test(x);\nexport function f() { return 1; }\n',
            'delete /}/.test(x);\nexport function f() { return 1; }\n',
            'foo / /}/.test(bar);\nexport function f() { return 1; }\n',
            'export function f() {}\n/export const fake = 1/.test(x);\n',
        ]
        for source in sources:
            with self.subTest(source=source):
                action, content, reason = outline_content(Path("regex-context.js"), source)
                self.assertNotIn("parse failed", reason or "")
                self.assertNotIn("fake", content)
                self.assertIn("export function f()", content)

    def test_multiline_headers_and_asi(self) -> None:
        sources = {
            'export\nconst x = 1;\nexport function f() { return 1; }\n': ("const x = ...;", "export function f() { ... }"),
            'export function\nf(){ return 1; }\n': ("export function\nf() { ... }",),
            'export default foo\n[bar];\nexport function f() { return 1; }\n': ("export default foo\n[bar];", "export function f() { ... }"),
            'export default foo\n{console.log("runtime");}\nexport function f() { return 1; }\n': ("export function f() { ... }",),
            'import foo from "./x"\nwith {type:"json"};\nexport function f() { return 1; }\n': ("with {type:\"json\"};", "export function f() { ... }"),
        }
        for source, required in sources.items():
            with self.subTest(source=source):
                action, content, reason = outline_content(Path("asi.js"), source)
                self.assertEqual(action, "outline", reason)
                for text in required:
                    self.assertIn(text, content)
                self.assertNotIn("runtime", content)

    def test_typescript_generics_and_typed_arrows(self) -> None:
        source = '''export function f(): Promise<{x:string}> { return Promise.resolve({x:"a"}); }
export class Box<T> extends Base<T> { method() { return 1; } }
export const typed: (x:number)=>number = (x)=>{ return x; };
'''
        self.assert_outline(
            "generics.ts",
            source,
            required=(
                "export function f(): Promise<{x:string}> { ... }",
                "export class Box<T> extends Base<T> { ... }",
                "export const typed: (x:number)=>number = (x)=> { ... }",
            ),
            forbidden=("return Promise", "return x"),
        )

    def test_jsx_text_is_opaque(self) -> None:
        sources = [
            'const view = <div>Don\'t panic</div>;\nexport function f() { return 1; }\n',
            '<div>export const fake = 1</div>;\nexport function f() { return 1; }\n',
            'const view = <div>https://example.com <span>Don\'t</span>{foo({x: "}"})}</div>;\nexport function f() { return 1; }\n',
        ]
        for source in sources:
            with self.subTest(source=source):
                action, content, reason = outline_content(Path("view.tsx"), source)
                self.assertEqual(action, "outline", reason)
                self.assertIn("export function f() { ... }", content)
                self.assertNotIn("fake", content)
                self.assertNotIn("Don't", content)

    def test_string_line_continuations_and_unicode_separators(self) -> None:
        source = 'export const text = "first\\\r\nsecond\u2028third";\nexport function f() { return 1; }\n'
        self.assert_outline(
            "strings.js",
            source,
            required=("export const text = ...;", "export function f() { ... }"),
        )

    def test_additional_regex_and_jsx_contexts(self) -> None:
        sources = [
            'a</export const fake = 1/.test(x);\nexport function f() { return 1; }\n',
            'label: {}\n/export const fake = 1/.test(x);\nexport function f() { return 1; }\n',
            'for await (const x of xs) /}/.test(x);\nexport function f() { return 1; }\n',
            'export class C extends /}/.test(x) {}\nexport function f() { return 1; }\n',
            '<div>export const fake = 1;</div>;\nexport function f() { return 1; }\n',
            'const identity = <T,>(value: T) => value\nconst view = <div />;\nexport function f() { return 1; }\n',
        ]
        for source in sources:
            with self.subTest(source=source):
                action, content, reason = outline_content(Path("context.js"), source)
                self.assertNotIn("parse failed", reason or "")
                self.assertNotIn("fake", content)
                self.assertIn("export function f()", content)

    def test_additional_asi_import_and_class_cases(self) -> None:
        sources = {
            'export default foo\ninstanceof Bar;\nexport function f() { return 1; }\n': ("instanceof Bar;",),
            'export default foo\nin Bar;\nexport function f() { return 1; }\n': ("in Bar;",),
            'export default foo\n!bar;\nexport function f() { return 1; }\n': ("export default foo",),
            'export default foo\n`tag`;\nexport function f() { return 1; }\n': ("`tag`;",),
            'export {foo}\nfrom\n"./x";\nexport function f() { return 1; }\n': ('from\n"./x";',),
            'import foo from "./x"\nwith\n{type:"json"};\nexport function f() { return 1; }\n': ("with\n{type:\"json\"};",),
            'export class C extends {} { method() { return 1; } }\n': ("export class C extends {} { ... }",),
        }
        for source, required in sources.items():
            with self.subTest(source=source):
                action, content, reason = outline_content(Path("cases.js"), source)
                self.assertEqual(action, "outline", reason)
                for text in required:
                    self.assertIn(text, content)
                self.assertNotIn("!bar", content)

    def test_statement_and_expression_brace_context(self) -> None:
        sources = {
            'export function f() {} /}/.test(x);\n': ("export function f() { ... }",),
            'export default {}\n/ 2 / 3;\nexport function f() { return 1; }\n': ("/ 2 / 3;", "export function f() { ... }"),
            'const f = function() {} / 2;\nexport function g() { return 1; }\n': ("export function g() { ... }",),
            'label: {}\n/export const fake = 1/.test(x);\nexport function f() { return 1; }\n': ("export function f() { ... }",),
        }
        for source, required in sources.items():
            with self.subTest(source=source):
                action, content, reason = outline_content(Path("braces.js"), source)
                self.assertNotIn("parse failed", reason or "")
                self.assertNotIn("fake", content)
                for text in required:
                    self.assertIn(text, content)

    def test_typescript_header_boundaries(self) -> None:
        sources = {
            'export declare function f(): T & { x: string };\n': "export declare function f(): T & { x: string };",
            'export function f<T>(): T extends { x: string } ? T : never { return null; }\n': "export function f<T>(): T extends { x: string } ? T : never { ... }",
            'export const f = <T,>(x: T) => { return x; };\n': "export const f = <T,>(x: T) => { ... }",
        }
        for source, required in sources.items():
            with self.subTest(source=source):
                action, content, reason = outline_content(Path("headers.ts"), source)
                self.assertEqual(action, "outline", reason)
                self.assertIn(required, content)
                self.assertNotIn("return null", content)
                self.assertNotIn("return x", content)

    def test_clause_words_do_not_continue_function_calls(self) -> None:
        sources = [
            'export default foo\nas(Bar);\nexport function f() { return 1; }\n',
            'import foo from "./x"\nfrom(Bar);\nexport function f() { return 1; }\n',
        ]
        for source in sources:
            with self.subTest(source=source):
                action, content, reason = outline_content(Path("clauses.js"), source)
                self.assertEqual(action, "outline", reason)
                self.assertNotIn("as(Bar)", content)
                self.assertNotIn("from(Bar)", content)
                self.assertIn("export function f() { ... }", content)

    def test_deep_jsx_is_iterative(self) -> None:
        value = "x"
        for _ in range(120):
            value = "<div>{" + value + "}</div>"
        source = "const view = " + value + ";\nexport function f() { return 1; }\n"
        self.assert_outline(
            "deep.jsx",
            source,
            required=("export function f() { ... }",),
            forbidden=("<div>",),
        )

    def test_deep_nested_templates_do_not_crash(self) -> None:
        def nested(depth: int) -> str:
            if depth == 0:
                return "`x`"
            return "`${" + nested(depth - 1) + "}`"

        source = "export const x = " + nested(150) + ";\n"
        self.assert_outline(
            "deep.js",
            source,
            required=("export const x = ...;",),
        )


if __name__ == "__main__":
    unittest.main()
