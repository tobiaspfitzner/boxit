from __future__ import annotations

import ast
import copy
import re
import textwrap
from pathlib import Path

from .js_lexer import mask_js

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
    r"(?<![A-Za-z0-9_$.])"
    r"(?P<prefix>(?:(?:export|default|async|abstract|declare)\s+)*)"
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
        pairs, depths = _delimiter_info(masked)
        declarations: list[str] = []
        has_declaration = False
        if source.startswith("#!"):
            end = 0
            while end < len(source) and source[end] not in "\r\n\u2028\u2029":
                end += 1
            declarations.append(source[:end].strip())
        index = 0
        while index < len(source):
            if depths[index] != 0 or masked[index].isspace() or masked[index] == ";":
                index += 1
                continue
            if _keyword_at(masked, index, "import") and _outline_static_import(masked, index):
                end = _outline_import_export_end(masked, depths, index)
                declarations.append(source[index:end].strip())
                has_declaration = True
                index = end
                continue
            if _keyword_at(masked, index, "export") and _is_export_list(masked, index):
                end = _outline_import_export_end(masked, depths, index)
                declarations.append(source[index:end].strip())
                has_declaration = True
                index = end
                continue
            match = _DECL_RE.match(masked, index)
            if match is not None:
                kind = match.group("kind")
                if kind in {"const", "let", "var"}:
                    parsed = _outline_variable_declaration(
                        source, masked, index, match, pairs, depths
                    )
                else:
                    parsed = _outline_block_declaration(
                        source, masked, index, match, kind, pairs, depths
                    )
                if parsed is not None:
                    declaration, index = parsed
                    if declaration:
                        declarations.append(declaration)
                        has_declaration = True
                    continue
                end = _outline_statement_end(masked, depths, index)
                index = max(end, index + 1)
                continue
            if _keyword_at(masked, index, "export"):
                end = _outline_statement_end(masked, depths, index)
                declaration = source[index:end].strip()
                if declaration:
                    declarations.append(declaration)
                    has_declaration = True
                index = max(end, index + 1)
                continue
            index += 1
    except (SyntaxError, ValueError, TypeError):
        return "included", text, PARSE_ERROR_REASON

    if not has_declaration:
        return "included", text, NO_DECLARATIONS_REASON
    outline = "\n".join(declarations)
    if len(outline) >= len(text):
        return "included", text, NOT_SHORTER_REASON
    return "outline", outline, "JS/TS outline"


def _outline_static_import(text: str, index: int) -> bool:
    next_index = _skip_space(text, index + len("import"))
    return next_index >= len(text) or text[next_index] not in "(."


def _is_export_list(text: str, index: int) -> bool:
    next_index = _skip_space(text, index + len("export"))
    if _keyword_at(text, next_index, "type"):
        next_index = _skip_space(text, next_index + len("type"))
    return next_index < len(text) and text[next_index] in "{*"


def _is_declaration_start(text: str, index: int) -> bool:
    if index >= len(text):
        return False
    if _keyword_at(text, index, "import") and _outline_static_import(text, index):
        return True
    if _keyword_at(text, index, "export"):
        return True
    return _DECL_RE.match(text, index) is not None


def _outline_import_export_end(text: str, depths: list[int], start: int) -> int:
    state = _OutlineScanState(text, start)
    lookahead = _OutlineLookahead(text)
    index = start
    module_string = False
    export_list_closed = False
    is_export = _keyword_at(text, start, "export")
    while index < len(text):
        state.advance(index)
        if depths[index] == 0 and text[index] == ";":
            return index + 1
        if depths[index] == 0 and text[index] in "'\"":
            module_string = True
        if is_export and text[index] == "}" and depths[index] == 1:
            export_list_closed = True
        if depths[index] == 0 and text[index] in "\r\n\u2028\u2029":
            next_index = state.next_significant(index)
            next_word, next_call, next_declaration = lookahead.at(next_index)
            previous_word = state.previous_word()
            previous_followed_call = next_index < len(text) and text[next_index] == "("
            if (
                next_word in _CLAUSE_WORDS | {"default"}
                and not next_call
            ) or (
                previous_word in _CLAUSE_WORDS | {"default"}
                and not previous_followed_call
            ):
                index += 1
                continue
            if module_string or export_list_closed:
                return index
            if next_declaration:
                return index
        index += 1
    return len(text)


_WORD_RE = re.compile(r"[A-Za-z_$][\w$]*")


def _word_at(text: str, index: int) -> str:
    match = _WORD_RE.match(text, index)
    return match.group(0) if match else ""


_BINARY_WORDS = {"extends", "implements", "instanceof", "in", "of"}
_CLAUSE_WORDS = {"from", "as", "with", "assert"}


def _followed_by_call(text: str, index: int) -> bool:
    end = index
    while end < len(text) and (text[end].isalnum() or text[end] in "_$"):
        end += 1
    end = _skip_space(text, end)
    return end < len(text) and text[end] == "("


class _OutlineScanState:
    __slots__ = ("text", "start", "last_index", "word_start", "next_index", "word_cache", "word_valid")

    def __init__(self, text: str, start: int):
        self.text = text
        self.start = start
        self.last_index = -1
        self.word_start = -1
        self.next_index = start
        self.word_cache = ""
        self.word_valid = False

    def advance(self, index: int) -> None:
        char = self.text[index]
        if char.isspace():
            return
        self.word_valid = False
        self.last_index = index
        if char.isalnum() or char in "_$":
            previous = self.text[index - 1] if index > self.start else ""
            if not previous or not (previous.isalnum() or previous in "_$"):
                self.word_start = index
        else:
            self.word_start = -1

    def previous_char(self) -> str:
        return self.text[self.last_index] if self.last_index >= self.start else ""

    def previous_word(self) -> str:
        if self.word_valid:
            return self.word_cache
        self.word_cache = ""
        if self.last_index >= self.start and self.word_start >= 0:
            char = self.text[self.last_index]
            if char.isalnum() or char in "_$":
                self.word_cache = self.text[self.word_start : self.last_index + 1]
        self.word_valid = True
        return self.word_cache

    def next_significant(self, index: int) -> int:
        if self.next_index <= index:
            self.next_index = index + 1
        while self.next_index < len(self.text) and self.text[self.next_index].isspace():
            self.next_index += 1
        return self.next_index


class _OutlineLookahead:
    __slots__ = ("text", "index", "word", "call", "declaration")

    def __init__(self, text: str):
        self.text = text
        self.index = -1
        self.word = ""
        self.call = False
        self.declaration = False

    def at(self, index: int) -> tuple[str, bool, bool]:
        if index != self.index:
            self.index = index
            self.word = _word_at(self.text, index)
            self.call = self.word in _CLAUSE_WORDS | {"default"} and _followed_by_call(self.text, index)
            self.declaration = _is_declaration_start(self.text, index)
        return self.word, self.call, self.declaration


_HEADER_WORDS = {
    "export",
    "default",
    "async",
    "abstract",
    "declare",
    "function",
    "class",
    "interface",
    "const",
    "let",
    "var",
    "type",
    "extends",
    "implements",
    "instanceof",
    "in",
    "of",
}


def _newline_continues(
    text: str,
    next_index: int,
    declaration_kind: str | None,
    previous: str,
    previous_word: str,
    next_word: str,
    next_followed_by_call: bool,
) -> bool:
    following = text[next_index] if next_index < len(text) else ""
    if previous and previous in "=([{,?:;+-*/%&|!~<>":
        return True
    if following and following in "+-" and next_index + 1 < len(text) and text[next_index + 1] == following:
        return False
    if following == "!" and next_index + 1 < len(text) and text[next_index + 1] == "=":
        return True
    if following in ("(", "[", "=", "+", "-", "*", "/", "%", "&", "|", "?", "<", ">", ":", ".", "`"):
        return True
    if following == "{" and declaration_kind in {"class", "interface", "function"}:
        return True
    if previous_word in _HEADER_WORDS | {"return", "throw", "case", "else", "do", "in", "of", "yield", "await"}:
        return True
    if next_word in _BINARY_WORDS:
        return True
    return next_word == "as" and not next_followed_by_call


def _outline_statement_end(
    text: str,
    depths: list[int],
    start: int,
    header_end: int | None = None,
    declaration_kind: str | None = None,
) -> int:
    state = _OutlineScanState(text, start)
    lookahead = _OutlineLookahead(text)
    index = start
    while index < len(text):
        state.advance(index)
        if depths[index] == 0 and text[index] == ";":
            return index + 1
        if depths[index] == 0 and text[index] in "\r\n\u2028\u2029":
            previous_word = state.previous_word()
            if (header_end is not None and index < header_end) or previous_word in _HEADER_WORDS:
                index += 1
                continue
            next_index = state.next_significant(index)
            next_word, next_call, next_declaration = lookahead.at(next_index)
            if next_declaration:
                return index
            if _newline_continues(
                text,
                next_index,
                declaration_kind,
                state.previous_char(),
                previous_word,
                next_word,
                next_call,
            ):
                index += 1
                continue
            return index
        index += 1
    return len(text)


def _find_header_char(
    text: str, start: int, char: str, depths: list[int], end: int
) -> int:
    for index in range(start, end):
        if depths[index] == 0 and text[index] == char:
            return index
        if depths[index] == 0 and text[index] == ";":
            return -1
    return -1


def _find_header_braces(
    text: str, start: int, depths: list[int], end: int
) -> list[int]:
    found: list[int] = []
    angle_depth = 0
    for index in range(start, end):
        if depths[index] != 0:
            continue
        char = text[index]
        if char == "<":
            angle_depth += 1
        elif char == ">" and angle_depth > 0:
            angle_depth -= 1
        elif char == "{" and angle_depth == 0:
            found.append(index)
        elif char == ";" and angle_depth == 0:
            break
    return found


def _has_type_operator(text: str) -> bool:
    angle_depth = 0
    for index, char in enumerate(text):
        if char == "<":
            angle_depth += 1
        elif char == ">" and angle_depth > 0:
            angle_depth -= 1
        elif angle_depth == 0 and (
            char in "&|?" or _keyword_at(text, index, "extends")
        ):
            return True
    return False


def _find_class_body_brace(
    text: str, start: int, depths: list[int], end: int
) -> int:
    found = -1
    for index in range(start, end):
        if depths[index] == 0 and text[index] == "{":
            found = index
    return found


def _find_arrow_outline(text: str, start: int, end: int, depths: list[int]) -> int:
    for index in range(start, end - 1):
        if depths[index] == 0 and text[index] == ";":
            return -1
        if depths[index] == 0 and text.startswith("=>", index):
            return index
    return -1


def _has_top_level_comma_outline(text: str, start: int, end: int, depths: list[int]) -> bool:
    angle_depth = 0
    for index in range(start, end):
        if depths[index] != 0:
            continue
        char = text[index]
        if char == "<":
            angle_depth += 1
        elif char == ">" and angle_depth > 0:
            angle_depth -= 1
        elif char == "," and angle_depth == 0:
            return True
    return False


def _find_type_assignment_outline(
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
    return assignments[0] if len(assignments) == 1 else -1


def _outline_block_declaration(
    source: str,
    masked: str,
    start: int,
    match: re.Match[str],
    kind: str,
    pairs: dict[int, int],
    depths: list[int],
) -> tuple[str, int] | None:
    statement_end = _outline_statement_end(
        masked, depths, start, match.end(), kind
    )
    if kind in {"class", "interface"}:
        opening = _find_class_body_brace(masked, match.end(), depths, statement_end)
        if opening < 0 or opening not in pairs:
            return None
        end = pairs[opening] + 1
        if end < len(masked) and masked[end] == ";":
            end += 1
        return source[start:opening].rstrip() + " { ... }", end

    if kind == "function":
        opening_paren = _find_header_char(masked, match.end(), "(", depths, statement_end)
        if opening_paren < 0 or opening_paren not in pairs:
            return None
        after_params = pairs[opening_paren] + 1
        candidates = _find_header_braces(masked, after_params, depths, statement_end)
        if not candidates:
            return source[start:statement_end].strip(), statement_end
        opening = candidates[-1]
        header = masked[after_params:opening]
        type_signature = len(candidates) == 1 and (
            "declare" in match.group("prefix")
            or re.match(r"\s*:\s*\{", masked[after_params : opening + 1])
            or _has_type_operator(header)
        )
        if type_signature:
            return source[start:statement_end].strip(), statement_end
        end = pairs[opening] + 1
        if end < len(masked) and masked[end] == ";":
            end += 1
        return source[start:opening].rstrip() + " { ... }", end

    if kind == "type":
        equals = _find_type_assignment_outline(masked, match.end(), statement_end, depths)
        if equals < 0:
            return source[start:statement_end].strip(), statement_end
        return source[start : equals + 1].rstrip() + " ...;", statement_end
    return None


def _outline_variable_declaration(
    source: str,
    masked: str,
    start: int,
    match: re.Match[str],
    pairs: dict[int, int],
    depths: list[int],
) -> tuple[str, int] | None:
    statement_end = _outline_statement_end(
        masked, depths, start, match.end(), "variable"
    )
    if _has_top_level_comma_outline(masked, match.end(), statement_end, depths):
        return source[start:statement_end].strip(), statement_end
    equals = _find_type_assignment_outline(masked, match.end(), statement_end, depths)
    prefix = match.group("prefix")
    exported = "export" in prefix or "declare" in prefix
    if equals < 0:
        if not exported:
            return None, statement_end
        return source[start:statement_end].strip(), statement_end

    arrow = _find_arrow_outline(masked, equals + 1, statement_end, depths)
    if arrow >= 0:
        body = _skip_space(masked, arrow + 2)
        if body < statement_end and masked[body] == "{" and body in pairs:
            end = pairs[body] + 1
            if end < len(masked) and masked[end] == ";":
                end += 1
            return source[start : arrow + 2].rstrip() + " { ... }", end
        return source[start : arrow + 2].rstrip() + " ...;", statement_end

    if not exported:
        return None, statement_end
    return source[start : equals + 1].rstrip() + " ...;", statement_end


def _keyword_at(text: str, index: int, keyword: str) -> bool:
    if index > 0 and (text[index - 1].isalnum() or text[index - 1] in "_$."):
        return False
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
    return _outline_import_export_end(text, depths, start)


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
    return mask_js(text)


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
