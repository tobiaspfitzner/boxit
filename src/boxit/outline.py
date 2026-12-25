from __future__ import annotations

import ast
import copy
import re
import textwrap
from pathlib import Path

JS_TS_SUFFIXES = frozenset({".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"})
OUTLINE_SUFFIXES = frozenset({".py", *JS_TS_SUFFIXES})
NOT_SHORTER_REASON = "fallback to full: processed output larger than or equal to original"
PARSE_ERROR_REASON = "fallback to full: outline parse failed"
NO_DECLARATIONS_REASON = "fallback to full: no supported outline declarations"
UNSUPPORTED_REASON = "fallback to full: unsupported Python structure"
_TYPE_ALIAS_TYPE = getattr(ast, "TypeAlias", ())
_OUTLINE_NODE_TYPES = (
    ast.Import,
    ast.ImportFrom,
    ast.ClassDef,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
) + ((ast.TypeAlias,) if hasattr(ast, "TypeAlias") else ())

_DECL_RE = re.compile(
    r"(?P<prefix>(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:abstract\s+|declare\s+)?)"
    r"(?P<kind>class|function|interface|type|const|let|var)\b"
)


def outline_content(path: Path, text: str) -> tuple[str, str, str | None] | None:
    suffix = path.suffix.lower()
    if suffix == ".py":
        return _python_outline(text)
    if suffix in JS_TS_SUFFIXES:
        return _js_ts_outline(text, suffix)
    return None


def _python_outline(text: str) -> tuple[str, str, str | None]:
    try:
        tree = ast.parse(text.removeprefix("\ufeff"))
        parents = {
            child: parent
            for parent in ast.walk(tree)
            for child in ast.iter_child_nodes(parent)
        }
        for node in ast.walk(tree):
            if not _is_outline_node(node) or _inside_function(node, parents):
                continue
            parent = parents.get(node)
            if parent is tree:
                continue
            if isinstance(parent, ast.ClassDef) and isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                continue
            return "included", text, UNSUPPORTED_REASON
        module_nodes = [node for node in tree.body if _is_outline_node(node)]
        if not module_nodes:
            return "included", text, NO_DECLARATIONS_REASON
        outline = "\n".join(_python_module_node(node) for node in module_nodes)
    except (SyntaxError, ValueError, TypeError):
        return "included", text, PARSE_ERROR_REASON

    if not outline.strip():
        return "included", text, NO_DECLARATIONS_REASON
    if len(outline) >= len(text):
        return "included", text, NOT_SHORTER_REASON
    return "outline", outline, "Python AST outline"


def _is_outline_node(node: ast.AST) -> bool:
    return isinstance(node, _OUTLINE_NODE_TYPES)


def _inside_function(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    current = parents.get(node)
    while current is not None:
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return True
        current = parents.get(current)
    return False


def _python_module_node(node: ast.AST) -> str:
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return ast.unparse(node)
    if _TYPE_ALIAS_TYPE and isinstance(node, _TYPE_ALIAS_TYPE):
        return ast.unparse(node)
    if isinstance(node, ast.ClassDef):
        return _python_class(node)
    return textwrap.indent(
        ast.unparse(_function_outline_node(node)), " " * node.col_offset
    )


def _python_class(node: ast.ClassDef) -> str:
    clone = copy.deepcopy(node)
    methods = [
        child
        for child in node.body
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    has_other_body = any(child not in methods for child in node.body)
    body = []
    if has_other_body:
        body.append(ast.Expr(value=ast.Constant(value=Ellipsis)))
    body.extend(_function_outline_node(method) for method in methods)
    clone.body = body or [ast.Expr(value=ast.Constant(value=Ellipsis))]
    return ast.unparse(clone)


def _function_outline_node(node: ast.AST) -> ast.AST:
    clone = copy.deepcopy(node)
    docstring = ast.get_docstring(node, clean=False) or ""
    lines = docstring.splitlines()
    body = []
    if lines and lines[0]:
        body.append(ast.Expr(value=ast.Constant(value=lines[0])))
    body.append(ast.Expr(value=ast.Constant(value=Ellipsis)))
    clone.body = body
    return clone


def _js_ts_outline(text: str, suffix: str) -> tuple[str, str, str | None]:
    source = text.removeprefix("\ufeff")
    try:
        masked = _mask_js(source)
        if suffix in {".jsx", ".tsx"} and _has_jsx(masked):
            raise ValueError("JSX requires full text")
        pairs, depths = _delimiter_info(masked)
        declarations: list[str] = []
        index = 0
        while index < len(source):
            if depths[index] != 0 or masked[index].isspace() or masked[index] == ";":
                index += 1
                continue
            is_export = _keyword_at(masked, index, "export")
            if _keyword_at(masked, index, "import") and _static_import(masked, index):
                end = _import_export_end(masked, index, depths)
                declarations.append(source[index:end].strip())
                index = end
                continue
            if is_export:
                next_index = _skip_space(masked, index + len("export"))
                if next_index < len(masked) and masked[next_index] in "{*":
                    end = _import_export_end(masked, index, depths)
                    declarations.append(source[index:end].strip())
                    index = end
                    continue
            match = _DECL_RE.match(masked, index)
            if match is None:
                if is_export:
                    raise ValueError("unsupported export")
                end = _statement_end(masked, index, depths)
                if _contains_declaration_keyword(masked, index, end):
                    raise ValueError("unsupported nested declaration")
                index = end if end > index else index + 1
                continue
            kind = match.group("kind")
            if kind in {"const", "let", "var"}:
                parsed = _arrow_declaration(source, masked, index, match, pairs, depths)
            else:
                parsed = _block_declaration(source, masked, index, match, kind, pairs, depths)
            if parsed is None:
                raise ValueError("unsupported declaration")
            declaration, index = parsed
            declarations.append(declaration)
    except (SyntaxError, ValueError, TypeError):
        return "included", text, PARSE_ERROR_REASON

    if not declarations:
        return "included", text, NO_DECLARATIONS_REASON
    outline = "\n".join(declarations)
    if len(outline) >= len(text):
        return "included", text, NOT_SHORTER_REASON
    return "outline", outline, "JS/TS outline"


def _keyword_at(text: str, index: int, keyword: str) -> bool:
    if not text.startswith(keyword, index):
        return False
    end = index + len(keyword)
    return end >= len(text) or not (text[end].isalnum() or text[end] in "_$")


def _static_import(text: str, index: int) -> bool:
    next_index = _skip_space(text, index + len("import"))
    return next_index >= len(text) or text[next_index] != "("


def _skip_space(text: str, index: int) -> int:
    while index < len(text) and text[index].isspace():
        index += 1
    return index


def _statement_end(text: str, start: int, depths: list[int]) -> int:
    index = start
    while index < len(text):
        if depths[index] == 0 and text[index] == ";":
            return index + 1
        if depths[index] == 0 and text[index] in "\r\n":
            return index
        index += 1
    return len(text)


def _import_export_end(text: str, start: int, depths: list[int]) -> int:
    for index in range(start, len(text)):
        if depths[index] == 0 and text[index] == ";":
            return index + 1
        if depths[index] == 0 and text[index] in "\r\n":
            raise ValueError("multiline import/export is unsupported")
    return len(text)


def _delimiter_info(text: str) -> tuple[dict[int, int], list[int]]:
    pairs: dict[int, int] = {}
    depths = [0] * (len(text) + 1)
    stack: list[tuple[str, int]] = []
    matching = {"(": ")", "[": "]", "{": "}"}
    closing = {value: key for key, value in matching.items()}
    depth = 0
    for index, char in enumerate(text):
        depths[index] = depth
        if char in matching:
            stack.append((char, index))
            depth += 1
        elif char in closing:
            if not stack or stack[-1][0] != closing[char]:
                raise ValueError("unbalanced delimiters")
            _, opening = stack.pop()
            pairs[opening] = index
            depth -= 1
    if stack or depth:
        raise ValueError("unbalanced delimiters")
    depths[len(text)] = depth
    return pairs, depths


def _find_top_level(
    text: str, start: int, char: str, depths: list[int], end: int | None = None
) -> int:
    limit = len(text) if end is None else end
    for index in range(start, limit):
        if depths[index] == 0 and text[index] == char:
            return index
        if depths[index] == 0 and text[index] == ";":
            return -1
        if depths[index] == 0 and text[index] in "\r\n":
            return -1
    return -1


def _find_arrow(text: str, start: int, depths: list[int]) -> int:
    for index in range(start, len(text) - 1):
        if depths[index] == 0 and text[index] == ";":
            return -1
        if depths[index] == 0 and text[index] in "\r\n":
            return -1
        if depths[index] == 0 and text.startswith("=>", index):
            return index
    return -1


def _block_declaration(
    source: str,
    masked: str,
    start: int,
    match: re.Match[str],
    kind: str,
    pairs: dict[int, int],
    depths: list[int],
) -> tuple[str, int] | None:
    if kind in {"class", "interface"}:
        opening = _find_top_level(masked, match.end(), "{", depths)
        if opening < 0 or opening not in pairs:
            raise ValueError("missing declaration body")
        closing = pairs[opening]
        end = closing + 1
        if end < len(masked) and masked[end] == ";":
            end += 1
        return source[start:opening].rstrip() + " { ... }", end

    if kind == "function":
        opening_paren = _find_top_level(masked, match.end(), "(", depths)
        if opening_paren < 0 or opening_paren not in pairs:
            raise ValueError("missing function parameters")
        after_params = pairs[opening_paren] + 1
        next_index = _skip_space(masked, after_params)
        if next_index < len(masked) and masked[next_index] == "{":
            opening = next_index
        else:
            opening = _find_top_level(masked, after_params, "{", depths)
        if opening < 0:
            if next_index < len(masked) and masked[next_index] == ":":
                after_colon = _skip_space(masked, next_index + 1)
                if after_colon < len(masked) and masked[after_colon] == "{":
                    raise ValueError("unsupported return type")
            end = _statement_end(masked, start, depths)
            return source[start:end].strip(), end
        between = masked[after_params : opening + 1]
        if re.match(r"\s*:\s*\{", between):
            raise ValueError("unsupported return type")
        declaration_end = _statement_end(masked, opening, depths)
        second_open = _find_top_level(
            masked, pairs[opening] + 1, "{", depths, declaration_end
        )
        if second_open >= 0:
            raise ValueError("unsupported return type")
        closing = pairs[opening]
        end = closing + 1
        if end < len(masked) and masked[end] == ";":
            end += 1
        return source[start:opening].rstrip() + " { ... }", end

    if kind == "type":
        end = _statement_end(masked, start, depths)
        equals = _find_type_assignment(masked, match.end(), end, depths)
        if equals < 0:
            raise ValueError("missing type assignment")
        return source[start : equals + 1].rstrip() + " ...;", end
    return None


def _arrow_declaration(
    source: str,
    masked: str,
    start: int,
    match: re.Match[str],
    pairs: dict[int, int],
    depths: list[int],
) -> tuple[str, int] | None:
    arrow = _find_arrow(masked, match.end(), depths)
    if arrow < 0:
        raise ValueError("unsupported variable declaration")
    if _has_top_level_comma(masked, match.end(), arrow, depths):
        raise ValueError("multiple declarators are unsupported")
    body = _skip_space(masked, arrow + 2)
    if body >= len(masked) or masked[body] != "{":
        raise ValueError("expression arrow body is unsupported")
    if body not in pairs:
        raise ValueError("unbalanced arrow body")
    closing = pairs[body]
    end = closing + 1
    if end < len(masked) and masked[end] == ";":
        end += 1
    next_index = _skip_space(masked, end)
    if next_index < len(masked) and masked[next_index] == ",":
        raise ValueError("multiple declarators are unsupported")
    return source[start : arrow + 2].rstrip() + " { ... }", end


def _find_type_assignment(
    text: str, start: int, end: int, depths: list[int]
) -> int:
    angle_depth = 0
    assignments: list[int] = []
    index = start
    while index < end:
        if depths[index] != 0:
            index += 1
            continue
        if text.startswith("=>", index):
            index += 2
            continue
        char = text[index]
        if char == "<":
            angle_depth += 1
        elif char == ">" and angle_depth > 0:
            angle_depth -= 1
        elif char == "=" and angle_depth == 0:
            assignments.append(index)
        index += 1
    if len(assignments) != 1:
        raise ValueError("expected exactly one type assignment")
    return assignments[0]


def _has_top_level_comma(text: str, start: int, end: int, depths: list[int]) -> bool:
    return any(
        depths[index] == 0 and text[index] == ","
        for index in range(start, end)
    )


def _contains_declaration_keyword(text: str, start: int, end: int) -> bool:
    keywords = (
        "export",
        "import",
        "class",
        "function",
        "interface",
        "type",
        "const",
        "let",
        "var",
        "namespace",
        "module",
        "enum",
        "abstract",
        "declare",
        "async",
        "using",
    )
    return any(
        _keyword_at(text, index, keyword)
        for index in range(start, end)
        for keyword in keywords
    )


def _mask_js(text: str) -> str:
    masked = list(text)
    index = 0
    previous_char = ""
    current_word = ""
    while index < len(text):
        if text.startswith("//", index):
            end = text.find("\n", index + 2)
            if end < 0:
                end = len(text)
            _blank(masked, index, end)
            index = end
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            if end < 0:
                raise ValueError("unterminated block comment")
            _blank(masked, index, end + 2)
            index = end + 2
            continue
        if text[index] in "'\"`":
            start = index
            index = _mask_quoted(text, masked, index)
            previous_char = text[index - 1] if index > start else text[start]
            current_word = ""
            continue
        if text[index] == "/" and _regex_allowed(previous_char, current_word):
            index = _mask_regex(text, masked, index)
            previous_char = "/"
            current_word = ""
            continue
        char = text[index]
        if char.isalnum() or char in "_$":
            current_word += char
            previous_char = char
        elif not char.isspace():
            previous_char = char
            current_word = ""
        index += 1
    return "".join(masked)


def _blank(masked: list[str], start: int, end: int) -> None:
    for index in range(start, end):
        if masked[index] not in "\r\n":
            masked[index] = " "


def _mask_quoted(text: str, masked: list[str], start: int) -> int:
    quote = text[start]
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            index += 1
            _blank(masked, start + 1, index - 1)
            return index
        if quote != "`" and char in "\r\n":
            raise ValueError("unterminated string")
        index += 1
    raise ValueError("unterminated string")


def _regex_allowed(previous_char: str, current_word: str) -> bool:
    if not previous_char:
        return True
    if previous_char in "=([{,!?:;&|+-*%^~<>":
        return True
    return current_word in {
        "return",
        "case",
        "throw",
        "typeof",
        "instanceof",
        "in",
        "of",
        "yield",
        "await",
        "else",
        "do",
    }


def _mask_regex(text: str, masked: list[str], start: int) -> int:
    index = start + 1
    in_class = False
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == "[":
            in_class = True
        elif char == "]":
            in_class = False
        elif char == "/" and not in_class:
            index += 1
            while index < len(text) and text[index].isalpha():
                index += 1
            _blank(masked, start, index)
            return index
        elif char in "\r\n":
            raise ValueError("unterminated regular expression")
        index += 1
    raise ValueError("unterminated regular expression")


def _has_jsx(text: str) -> bool:
    previous_char = ""
    current_word = ""
    index = 0
    while index < len(text):
        if text[index] == "<":
            match = re.match(r"<\s*/?\s*[A-Za-z]", text[index : index + 32])
            if match:
                closing = re.match(r"<\s*/", match.group(0)) is not None
                if (
                    not previous_char
                    or closing
                    or previous_char in "=([{,?>;"
                    or current_word in {"return", "case", "yield"}
                ):
                    return True
        char = text[index]
        if char.isalnum() or char in "_$":
            current_word += char
            previous_char = char
        elif not char.isspace():
            previous_char = char
            current_word = ""
        index += 1
    return "<>" in text
