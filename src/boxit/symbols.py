from __future__ import annotations

import ast
import hashlib
from bisect import bisect_right
import json
import re
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

from .ai import AIConfig, AIError, _parse_symbol_summary_response, _request_json
from .budget import matches_focus
from .outline import (
    JS_TS_SUFFIXES,
    OUTLINE_SUFFIXES,
    _DECL_RE,
    _delimiter_info,
    _find_arrow_outline,
    _find_header_char,
    _find_type_assignment_outline,
    _has_top_level_comma_outline,
    _outline_import_export_end,
    _is_declaration_start,
    _keyword_at,
    _mask_js,
    _outline_statement_end,
    _outline_static_import,
    _skip_space,
    outline_content,
)


@dataclass
class Symbol:
    path: str
    name: str
    kind: str
    start: int
    end: int
    body_start: int
    body_end: int
    body: str
    focused: bool = False
    children: list[Symbol] = field(default_factory=list)

    @property
    def key(self) -> tuple[str, str, int]:
        return self.path, self.name, self.start


_METHOD_RE = re.compile(
    r"(?P<prefix>(?:(?:static|async|get|set|abstract|declare|public|private|protected|readonly|override)\s+)*)"
    r"(?P<name>[A-Za-z_$][\w$]*)\s*(?=\()"
)
_NON_METHOD_WORDS = {"if", "for", "while", "switch", "catch", "with", "return", "new"}


def _tokens(chars: int) -> int:
    return (chars + 3) // 4


class _RelativeDepths:
    __slots__ = ("depths", "base")

    def __init__(self, depths: list[int], base: int):
        self.depths = depths
        self.base = base

    def __getitem__(self, index: int) -> int:
        return self.depths[index] - self.base

    def __len__(self) -> int:
        return len(self.depths)


def _python_symbols(text: str, relative_path: str, focus: tuple[str, ...]) -> list[Symbol]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(text.removeprefix("\ufeff"))
    except (SyntaxError, ValueError) as exc:
        raise ValueError(f"Python parse failed: {exc}") from exc

    data = text.encode("utf-8")
    lines = data.splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))

    def byte_offset(line: int, column: int) -> int:
        return starts[line - 1] + column

    symbol_types = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    parents = {
        child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }
    nodes = sorted(
        (node for node in ast.walk(tree) if isinstance(node, symbol_types)),
        key=lambda node: (node.lineno, node.col_offset),
    )
    child_map = {node: [] for node in nodes}
    roots = []
    for node in nodes:
        ancestor = parents.get(node)
        while ancestor is not None and not isinstance(ancestor, symbol_types):
            ancestor = parents.get(ancestor)
        if ancestor is None:
            roots.append(node)
        else:
            child_map[ancestor].append(node)

    def build(node: ast.AST, parent: str, ancestor_focus: bool) -> Symbol:
        short_name = node.name
        name = f"{parent}.{short_name}" if parent else short_name
        own_focus = matches_focus(f"{relative_path} {name}", focus)
        children = [
            build(child, name, ancestor_focus or own_focus)
            for child in child_map[node]
        ]
        focused = ancestor_focus or own_focus or any(child.focused for child in children)
        body_start = byte_offset(node.body[0].lineno, node.body[0].col_offset)
        body_end = byte_offset(node.end_lineno, node.end_col_offset)
        start = byte_offset(node.lineno, node.col_offset)
        end = byte_offset(node.end_lineno, node.end_col_offset)
        kind = "class" if isinstance(node, ast.ClassDef) else "function"
        return Symbol(
            path=relative_path,
            name=name,
            kind=kind,
            start=start,
            end=end,
            body_start=body_start,
            body_end=body_end,
            body=data[body_start:body_end].decode("utf-8"),
            focused=focused,
            children=children,
        )

    return [build(node, "", False) for node in roots]


def _declaration_name(source: str, match: re.Match[str], kind: str) -> str:
    header = source[match.start() : match.end() + 200]
    if kind == "class":
        found = re.search(r"\bclass\s+([A-Za-z_$][\w$]*)", header)
    elif kind == "function":
        found = re.search(r"\bfunction\s*\*?\s*([A-Za-z_$][\w$]*)?", header)
    else:
        found = re.search(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)", header)
    if found is None or not found.group(1):
        return "anonymous"
    return found.group(1)


def _is_type_only_brace(masked: str, start: int, end: int) -> bool:
    header = masked[start:end].rstrip()
    if not header:
        return False
    if header.endswith((":", "&", "|", "?")):
        return True
    match = re.search(r"([A-Za-z_$][\w$]*)$", header)
    return bool(match and match.group(1) in {"extends", "implements"})


def _js_callable(
    masked: str,
    match: re.Match[str],
    kind: str,
    pairs: dict[int, int],
    depths: list[int],
    end: int | None = None,
) -> tuple[int, int, int] | None:
    limit = len(masked) if end is None else end
    if "declare" in (match.group("prefix") or ""):
        return None
    if kind == "class":
        index = match.end()
        header_start = index
    elif kind in {"function", "method"}:
        opening_paren = _find_header_char(
            masked, match.end(), "(", depths, limit
        )
        if opening_paren < 0 or opening_paren not in pairs:
            return None
        index = pairs[opening_paren] + 1
        if index > limit:
            return None
        header_start = index
    else:
        return None

    angle_depth = 0
    while index < limit:
        char = masked[index]
        if char in "([{" and index in pairs:
            if char == "{" and depths[index] == 0 and angle_depth == 0:
                if not _is_type_only_brace(masked, header_start, index):
                    closing = pairs[index]
                    if closing >= limit:
                        return None
                    symbol_end = closing + 1
                    if symbol_end < limit and masked[symbol_end] == ";":
                        symbol_end += 1
                    return index + 1, closing, symbol_end
            index = pairs[index] + 1
            continue
        if char == "<":
            angle_depth += 1
        elif char == ">" and angle_depth > 0:
            angle_depth -= 1
        elif depths[index] == 0 and angle_depth == 0:
            if char in ";}":
                return None
            if char in "\r\n\u2028\u2029":
                next_index = index + 1
                while next_index < limit and masked[next_index].isspace():
                    next_index += 1
                if next_index >= limit:
                    return None
                if _is_declaration_start(masked, next_index):
                    return None
                if kind == "method":
                    method_match = _METHOD_RE.match(masked, next_index)
                    if method_match and method_match.group("name") not in _NON_METHOD_WORDS:
                        return None
        index += 1
    return None


def _js_arrow(
    masked: str,
    match: re.Match[str],
    pairs: dict[int, int],
    depths: list[int],
) -> tuple[int, int, int] | None:
    statement_end = _outline_statement_end(
        masked, depths, match.start(), match.end(), "variable"
    )
    if _has_top_level_comma_outline(masked, match.end(), statement_end, depths):
        return None
    assignment = _find_type_assignment_outline(
        masked, match.end(), statement_end, depths
    )
    if assignment < 0:
        return None
    arrow = _find_arrow_outline(masked, assignment + 1, statement_end, depths)
    if arrow < 0:
        return None
    body = _skip_space(masked, arrow + 2)
    if body >= statement_end or masked[body] != "{" or body not in pairs:
        return None
    closing = pairs[body]
    end = closing + 1
    if end < len(masked) and masked[end] == ";":
        end += 1
    next_index = _skip_space(masked, end)
    if next_index < statement_end and masked[next_index] == ",":
        return None
    return body + 1, closing, end


def _js_symbols(text: str, relative_path: str, focus: tuple[str, ...]) -> list[Symbol]:
    # shortcut: conservative JS/TS subset; extend the scanner for unsupported nested syntax.
    if "\u2028" in text or "\u2029" in text:
        raise ValueError("JavaScript line separators require full text")
    masked = _mask_js(text)
    pairs, depths = _delimiter_info(masked)

    def scan(
        start: int,
        end: int,
        parent: str,
        ancestor_focus: bool,
        class_scope: bool,
        depth: int = 0,
    ) -> list[Symbol]:
        # shortcut: symbol nesting beyond 100 levels falls back to full text.
        if depth > 100:
            raise ValueError("symbol nesting too deep")
        if start >= end:
            return []
        base_depth = depths[start]
        relative_depths = _RelativeDepths(depths, base_depth)
        symbols: list[Symbol] = []
        index = start
        while index < end:
            if relative_depths[index] != 0 or masked[index].isspace() or masked[index] in ";}":
                index += 1
                continue
            is_export = _keyword_at(masked, index, "export")
            if _keyword_at(masked, index, "import") and _outline_static_import(masked, index):
                index = _outline_import_export_end(masked, relative_depths, index)
                continue
            if is_export:
                next_index = _skip_space(masked, index + len("export"))
                if next_index < len(masked) and masked[next_index] in "{*":
                    index = _outline_import_export_end(masked, relative_depths, index)
                    continue

            if relative_depths[index] == 0 and masked[index] in "([{" and index in pairs:
                index = min(pairs[index] + 1, end)
                continue

            match = _DECL_RE.match(masked, index)
            method_match = None
            method = False
            if match is None and class_scope:
                method_match = _METHOD_RE.match(masked, index)
                if method_match is not None and method_match.group("name") not in _NON_METHOD_WORDS:
                    method = True
                    match = method_match
            if match is None:
                index += 1
                continue

            kind = match.group("kind") if not method else "method"
            prefix = match.group("prefix") or ""
            if (
                kind in {"interface", "type"}
                or "declare" in prefix
                or relative_path.lower().endswith(".d.ts")
            ):
                index = max(
                    _outline_statement_end(
                        masked, relative_depths, index, match.end(), kind
                    ),
                    index + 1,
                )
                continue
            if kind in {"const", "let", "var"}:
                try:
                    parsed_arrow = _js_arrow(masked, match, pairs, relative_depths)
                except (ValueError, SyntaxError, TypeError):
                    parsed_arrow = None
                if parsed_arrow is None:
                    index = max(
                        _outline_statement_end(
                            masked, relative_depths, index, match.end(), "variable"
                        ),
                        index + 1,
                    )
                    continue
                body_start, body_end, symbol_end = parsed_arrow
                short_name = _declaration_name(text, match, kind)
            else:
                try:
                    parsed = _js_callable(
                        masked, match, kind, pairs, relative_depths, end
                    )
                except (ValueError, SyntaxError, TypeError):
                    parsed = None
                if parsed is None:
                    index = max(
                        _outline_statement_end(
                            masked,
                            relative_depths,
                            index,
                            match.end(),
                            "function" if kind == "method" else kind,
                        ),
                        index + 1,
                    )
                    continue
                body_start, body_end, symbol_end = parsed
                short_name = (
                    match.group("name")
                    if method
                    else _declaration_name(text, match, kind)
                )
            name = f"{parent}.{short_name}" if parent else short_name
            own_focus = matches_focus(f"{relative_path} {name}", focus)
            children = scan(
                body_start,
                body_end,
                name,
                ancestor_focus or own_focus,
                kind == "class",
                depth + 1,
            )
            focused = ancestor_focus or own_focus or any(child.focused for child in children)
            symbols.append(
                Symbol(
                    path=relative_path,
                    name=name,
                    kind=kind,
                    start=index,
                    end=symbol_end,
                    body_start=body_start,
                    body_end=body_end,
                    body=text[body_start:body_end],
                    focused=focused,
                    children=children,
                )
            )
            index = max(symbol_end, index + 1)
        return symbols

    return scan(0, len(text), "", False, False)


def _walk_symbols(symbols: list[Symbol]):
    for symbol in symbols:
        yield symbol
        yield from _walk_symbols(symbol.children)


def _symbol_details(path: Path, text: str) -> list[dict[str, object]]:
    source_text = text.removeprefix("\ufeff")
    suffix = path.suffix.lower()
    if suffix == ".py":
        symbols = _python_symbols(source_text, path.as_posix(), ())
        source: str | bytes = source_text.encode("utf-8")
    elif suffix in JS_TS_SUFFIXES:
        symbols = _js_symbols(source_text, path.as_posix(), ())
        source = source_text
    else:
        return []

    line_starts = [0]
    for line in source.splitlines(keepends=True):
        line_starts.append(line_starts[-1] + len(line))

    details = []
    for symbol in sorted(_walk_symbols(symbols), key=lambda item: item.start):
        raw_source = source[symbol.start : symbol.end]
        if isinstance(raw_source, bytes):
            raw_source = raw_source.decode("utf-8")
        start_line = bisect_right(line_starts, symbol.start)
        end_line = bisect_right(line_starts, max(symbol.start, symbol.end - 1))
        details.append(
            {
                "name": symbol.name,
                "kind": symbol.kind,
                "start_line": start_line,
                "end_line": end_line,
                "est_tokens": (len(raw_source) + 3) // 4,
                "source": raw_source,
            }
        )
    return details


def list_symbols(path: Path, text: str) -> list[dict[str, object]]:
    return [
        {key: value for key, value in detail.items() if key != "source"}
        for detail in _symbol_details(path, text)
    ]


def extract_symbol(path: Path, text: str, name: str) -> dict[str, object] | None:
    details = _symbol_details(path, text)
    matches = [detail for detail in details if detail["name"] == name]
    if not matches:
        matches = [
            detail
            for detail in details
            if str(detail["name"]).endswith(f".{name}")
        ]
    if not matches:
        return None
    if len(matches) > 1:
        names = ", ".join(str(detail["name"]) for detail in matches)
        raise ValueError(f"Ambiguous symbol {name!r}; matches: {names}")
    return dict(matches[0])


def _python_top_level_ballast(
    text: str, symbols: list[Symbol], minimum_tokens: int
) -> list[tuple[int, int, str, str, str]]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(text.removeprefix("\ufeff"))
    except (SyntaxError, ValueError):
        return []
    data = text.encode("utf-8")
    starts = [0]
    for line in data.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))

    def offset(line: int, column: int) -> int:
        return starts[line - 1] + column

    symbol_spans = [(symbol.start, symbol.end) for symbol in _walk_symbols(symbols)]
    replacements = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue
        start = offset(node.lineno, node.col_offset)
        end = offset(node.end_lineno, node.end_col_offset)
        if end <= start or any(start < symbol_end and end > symbol_start for symbol_start, symbol_end in symbol_spans):
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            start = offset(node.value.lineno, node.value.col_offset)
            end = offset(node.value.end_lineno, node.value.end_col_offset)
            if end <= start or any(start < symbol_end and end > symbol_start for symbol_start, symbol_end in symbol_spans):
                continue
        if _tokens(end - start) < minimum_tokens:
            continue
        replacements.append((start, end, "...", "outline", "symbol outline fallback"))
    return replacements


def _js_top_level_ballast(
    text: str, symbols: list[Symbol], minimum_tokens: int, focus: tuple[str, ...] = ()
) -> list[tuple[int, int, str, str, str]]:
    masked = _mask_js(text)
    _, depths = _delimiter_info(masked)
    symbol_list = sorted(_walk_symbols(symbols), key=lambda symbol: symbol.start)
    symbol_starts = [symbol.start for symbol in symbol_list]
    symbols_by_start = {symbol.start: symbol for symbol in symbol_list}
    symbols_by_body_end = {symbol.body_end: symbol for symbol in symbol_list}
    replacements = []
    index = 0
    while index < len(masked):
        if index in symbols_by_body_end:
            index = symbols_by_body_end[index].end
            continue
        current = symbols_by_start.get(index)
        if current is not None:
            own_focus = matches_focus(f"{current.path} {current.name}", focus)
            if own_focus or (current.focused and not current.children):
                index = current.end
            else:
                index = current.body_start
            continue
        char = masked[index]
        if char.isspace() or char in ";}":
            index += 1
            continue
        start = index
        statement_depths = _RelativeDepths(depths, depths[start])
        end = _outline_statement_end(masked, statement_depths, start)
        if end <= start:
            index += 1
            continue
        next_symbol = bisect_right(symbol_starts, index)
        if next_symbol < len(symbol_starts) and symbol_starts[next_symbol] < end:
            index = symbol_starts[next_symbol]
            continue
        next_index = _skip_space(masked, end)
        chained = False
        while next_index < len(masked) and any(
            _keyword_at(masked, next_index, word)
            for word in ("else", "catch", "finally", "while")
        ):
            chained = True
            chain_depths = _RelativeDepths(depths, depths[next_index])
            next_end = _outline_statement_end(masked, chain_depths, next_index)
            if next_end <= next_index:
                break
            next_index = _skip_space(masked, next_end)
        if chained:
            index = max(next_index, index + 1)
            continue
        match = _DECL_RE.match(masked, start)
        if match and match.group("kind") in {"const", "let", "var"}:
            if _has_top_level_comma_outline(masked, match.end(), end, statement_depths):
                index = end
                continue
            assignment = _find_type_assignment_outline(
                masked, match.end(), end, statement_depths
            )
            if assignment < 0 or _find_arrow_outline(
                masked, assignment + 1, end, statement_depths
            ) >= 0:
                index = end
                continue
            initializer_start = _skip_space(masked, assignment + 1)
            initializer_end = end
            while initializer_end > initializer_start and (
                masked[initializer_end - 1].isspace() or masked[initializer_end - 1] == ";"
            ):
                initializer_end -= 1
            if (
                _tokens(initializer_end - initializer_start) >= minimum_tokens
                and not re.search(r"\b(function|class)\b", masked[initializer_start:initializer_end])
            ):
                replacements.append(
                    (initializer_start, initializer_end, "null", "outline", "symbol outline fallback")
                )
            index = end
            continue
        if _keyword_at(masked, start, "import"):
            index = end
            continue
        if _keyword_at(masked, start, "export"):
            default_index = _skip_space(masked, start + len("export"))
            if _keyword_at(masked, default_index, "default"):
                expression_start = _skip_space(masked, default_index + len("default"))
                expression_end = end
                while expression_end > expression_start and (
                    masked[expression_end - 1].isspace() or masked[expression_end - 1] == ";"
                ):
                    expression_end -= 1
                if (
                    _tokens(expression_end - expression_start) >= minimum_tokens
                    and not re.search(r"\b(function|class)\b", masked[expression_start:expression_end])
                ):
                    replacements.append(
                        (expression_start, expression_end, "null", "outline", "symbol outline fallback")
                    )
            index = end
            continue
        if match is not None:
            index = end
            continue
        if end == len(masked) and masked[end - 1] not in "};":
            index = end
            continue
        if _tokens(end - start) >= minimum_tokens:
            replacements.append((start, end, "/* ... */", "outline", "symbol outline fallback"))
        index = end
    return replacements


def _candidates(
    symbols: list[Symbol], minimum_tokens: int, include_small_parents: bool = False
):
    for symbol in symbols:
        if symbol.focused:
            yield from _candidates(
                symbol.children, minimum_tokens, include_small_parents
            )
            continue
        if _tokens(len(symbol.body)) < minimum_tokens:
            if include_small_parents or not symbol.children:
                yield symbol
            else:
                yield from _candidates(
                    symbol.children, minimum_tokens, include_small_parents
                )
            continue
        if symbol.kind != "class":
            yield symbol
            continue
        yield from _candidates(
            symbol.children, minimum_tokens, include_small_parents
        )


def _compact_js_header(header: str) -> str:
    if any(marker in header for marker in ("`", "/*", "//")):
        return header
    result = []
    quote = None
    index = 0
    while index < len(header):
        char = header[index]
        if quote is not None:
            result.append(char)
            if char == "\\" and index + 1 < len(header):
                result.append(header[index + 1])
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if char in "'\"":
            quote = char
            result.append(char)
            index += 1
            continue
        if char in "\r\n\u2028\u2029":
            index += 1
            while index < len(header) and header[index].isspace():
                index += 1
            result.append(" ")
            continue
        result.append(char)
        index += 1
    return "".join(result)


def _js_signature_children(symbol: Symbol, text: str) -> str:
    separator = "" if all(
        child.kind in {"function", "class", "method"} for child in symbol.children
    ) else " "
    return separator.join(_js_signature_outline(child, text) for child in symbol.children)


def _js_signature_outline(symbol: Symbol, text: str) -> str:
    header = _compact_js_header(text[symbol.start : symbol.body_start].rstrip())
    if header.endswith("{"):
        header = header[:-1].rstrip()
    if not symbol.children:
        return header + "{}"
    return header + "{" + _js_signature_children(symbol, text) + "}"


def _js_body_from_declaration(symbol: Symbol, declaration: str, text: str) -> str:
    if declaration == text[symbol.start : symbol.end]:
        return text[symbol.body_start : symbol.body_end]
    header = _compact_js_header(text[symbol.start : symbol.body_start].rstrip())
    if header.endswith("{"):
        header = header[:-1].rstrip()
    prefix = header + "{"
    if declaration.startswith(prefix) and declaration.endswith("}"):
        return declaration[len(prefix) : -1]
    return declaration


def _mixed_js_symbol(
    symbol: Symbol,
    text: str,
    replacements: dict,
    focus: tuple[str, ...],
) -> tuple[str, set[str]]:
    if matches_focus(f"{symbol.path} {symbol.name}", focus):
        return text[symbol.start : symbol.end], set()
    header = _compact_js_header(text[symbol.start : symbol.body_start].rstrip())
    if header.endswith("{"):
        header = header[:-1].rstrip()
    if not symbol.children:
        replacement = replacements.get(symbol.key)
        if replacement is None:
            return header + "{}", set()
        body, action, _ = replacement
        return header + "{" + body + "}", {action}
    parts = []
    part_kinds = []
    actions = set()
    for child in symbol.children:
        if matches_focus(f"{child.path} {child.name}", focus):
            parts.append(text[child.start : child.end])
            part_kinds.append(child.kind)
            continue
        replacement = replacements.get(child.key)
        if replacement is not None:
            body, action, _ = replacement
            child_header = _compact_js_header(text[child.start : child.body_start].rstrip())
            if child_header.endswith("{"):
                child_header = child_header[:-1].rstrip()
            parts.append(child_header + "{" + body + "}")
            part_kinds.append(child.kind)
            actions.add(action)
        elif child.focused:
            mixed, child_actions = _mixed_js_symbol(child, text, replacements, focus)
            parts.append(mixed)
            part_kinds.append(child.kind)
            actions.update(child_actions)
        else:
            parts.append(_js_signature_outline(child, text))
            part_kinds.append(child.kind)
    separator = "" if all(
        kind in {"function", "class", "method"} for kind in part_kinds
    ) else " "
    return header + "{" + separator.join(parts) + "}", actions


def _apply_mixed_js_replacements(
    symbols: list[Symbol], text: str, replacements: dict, focus: tuple[str, ...]
) -> None:
    mixed_symbols = []

    def collect(items):
        for symbol in items:
            if matches_focus(f"{symbol.path} {symbol.name}", focus):
                continue
            if symbol.focused:
                mixed_symbols.append(symbol)
            else:
                collect(symbol.children)

    collect(symbols)
    all_symbols = {symbol.key: symbol for symbol in _walk_symbols(symbols)}
    for symbol in mixed_symbols:
        mixed, actions = _mixed_js_symbol(symbol, text, replacements, focus)
        body = _js_body_from_declaration(symbol, mixed, text)
        if len(body) >= len(symbol.body):
            continue
        for key in list(replacements):
            other = all_symbols[key]
            if (
                other.key != symbol.key
                and symbol.body_start <= other.body_start
                and other.body_end <= symbol.body_end
            ):
                del replacements[key]
        action = "summarized" if "summarized" in actions else "outline"
        reason = "symbol summary" if action == "summarized" else "symbol outline fallback"
        replacements[symbol.key] = (body, action, reason)


def _summary_marker(symbol: Symbol, summary: dict, suffix: str) -> str:
    compact = json.dumps(summary, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if suffix == ".py":
        return f'"""@boxit-summary {compact}"""'
    # JSON's \/ escape keeps untrusted values inside the JS comment.
    compact = compact.replace("/", "\\/")
    return f"/* @boxit-summary {compact} */"


def _fallback_replacement(symbol: Symbol, suffix: str) -> str | None:
    outline = "..." if suffix == ".py" else "/* ... */"
    return outline if len(outline) < len(symbol.body) else None


def render_symbols(
    path: Path,
    text: str,
    config: AIConfig,
    focus: tuple[str, ...],
    cache_dir: Path,
    source_root: Path,
) -> tuple[str, str | None, str | None, list[str]]:
    suffix = path.suffix.lower()
    if suffix not in OUTLINE_SUFFIXES:
        return text, None, None, []
    relative_path = path.relative_to(source_root).as_posix()
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    source_text = text[1:] if bom else text
    if relative_path.lower().endswith(".d.ts"):
        return text, None, None, []
    try:
        if suffix == ".py":
            symbols = _python_symbols(source_text, relative_path, focus)
        elif suffix in JS_TS_SUFFIXES:
            symbols = _js_symbols(source_text, relative_path, focus)
        else:
            return text, None, None, []
    except (SyntaxError, ValueError, UnicodeError) as exc:
        return text, None, None, [f"symbol summarization skipped for {relative_path}: {exc}"]

    candidates = list(
        _candidates(
            symbols,
            config.symbol_min_tokens,
            include_small_parents=suffix != ".py",
        )
    )
    try:
        if suffix == ".py":
            extra = _python_top_level_ballast(
                source_text, symbols, 1
            )
        else:
            extra = _js_top_level_ballast(
                source_text, symbols, 1, focus
            )
    except (SyntaxError, ValueError, TypeError):
        extra = []
    if not candidates and not extra:
        return text, None, None, []

    warnings: list[str] = []
    replacements: dict[tuple[str, str, int], tuple[str, str, str]] = {}
    ai_candidates = [
        symbol for symbol in candidates if _tokens(len(symbol.body)) >= config.symbol_min_tokens
    ]
    for symbol in candidates:
        if _tokens(len(symbol.body)) >= config.symbol_min_tokens:
            continue
        if symbol.children and suffix != ".py":
            stub = _js_signature_children(symbol, source_text)
        else:
            stub = "..." if suffix == ".py" else ""
        if len(stub) < len(symbol.body):
            replacements[symbol.key] = (stub, "outline", "symbol outline fallback")

    def summarize(symbol: Symbol) -> dict:
        body_hash = hashlib.sha256(symbol.body.encode("utf-8")).hexdigest()
        cache_material = json.dumps(
            [symbol.path, symbol.name, body_hash, config.model],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        cache_key = hashlib.sha256(cache_material.encode("utf-8")).hexdigest()

        def validate(response: object) -> bool:
            _parse_symbol_summary_response(response)
            return True

        payload = {
            "model": config.model,
            "messages": [
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "path": symbol.path,
                            "symbol": symbol.name,
                            "body": symbol.body,
                            "instructions": "Return only compact JSON with role, calls and risks.",
                        },
                        ensure_ascii=False,
                    ),
                }
            ],
        }
        response = _request_json(
            config,
            payload,
            cache_key,
            cache_dir,
            validator=validate,
            source_root=source_root,
        )
        return _parse_symbol_summary_response(response)

    failed = False
    successful = 0
    with ThreadPoolExecutor(max_workers=max(1, min(config.workers, len(ai_candidates)))) as executor:
        futures = {executor.submit(summarize, symbol): symbol for symbol in ai_candidates}
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                summary = future.result()
                marker = _summary_marker(symbol, summary, suffix)
                if len(marker) >= len(symbol.body):
                    raise AIError("symbol summary is not shorter")
                replacements[symbol.key] = (marker, "summarized", "symbol summary")
                successful += 1
            except Exception as exc:
                failed = True
                warnings.append(f"symbol summary failed for {symbol.path} {symbol.name}: {exc}")
                outline = _fallback_replacement(symbol, suffix)
                if outline is not None:
                    replacements[symbol.key] = (outline, "outline", "symbol outline fallback")

    def apply_replacements(replacements: dict, by_key: dict, extra=()) -> tuple[str, set[str]]:
        intervals = [
            (
                by_key[key].body_start,
                by_key[key].body_end,
                replacement,
                action,
                reason,
            )
            for key, (replacement, action, reason) in replacements.items()
        ]
        intervals.sort(key=lambda item: item[0])
        for left, right in zip(intervals, intervals[1:]):
            if right[0] < left[1]:
                raise ValueError("overlapping symbol replacements")
        accepted = []
        last_end = -1
        symbol_index = 0
        for item in sorted(extra, key=lambda item: item[0]):
            start, end = item[0], item[1]
            while symbol_index < len(intervals) and intervals[symbol_index][1] <= start:
                symbol_index += 1
            if symbol_index < len(intervals) and end > intervals[symbol_index][0]:
                continue
            if start < last_end:
                continue
            accepted.append(item)
            last_end = end
        intervals.extend(accepted)
        intervals.sort(key=lambda item: item[0], reverse=True)
        if suffix == ".py":
            rendered = source_text.encode("utf-8")
            for start, end, replacement, _, _ in intervals:
                rendered = rendered[:start] + replacement.encode("utf-8") + rendered[end:]
            rendered_text = rendered.decode("utf-8")
        else:
            rendered_text = source_text
            for start, end, replacement, _, _ in intervals:
                rendered_text = rendered_text[:start] + replacement + rendered_text[end:]
        return rendered_text, {item[3] for item in intervals}

    if suffix != ".py":
        _apply_mixed_js_replacements(symbols, source_text, replacements, focus)
        by_key = {symbol.key: symbol for symbol in _walk_symbols(symbols)}
    else:
        by_key = {symbol.key: symbol for symbol in candidates}
    rendered_text, actions = apply_replacements(replacements, by_key, extra)
    if failed and successful == 0:
        def walk(items):
            for symbol in items:
                yield symbol
                yield from walk(symbol.children)

        all_symbols = list(walk(symbols))
        has_focused = any(symbol.focused for symbol in all_symbols)
        large_parent = any(
            symbol.children and _tokens(len(symbol.body)) >= config.symbol_min_tokens
            for symbol in all_symbols
        )
        if not has_focused and (large_parent or len(rendered_text) * 2 > len(source_text)):
            try:
                outline = outline_content(path, source_text)
            except (SyntaxError, ValueError, TypeError):
                outline = None
            if (
                outline is not None
                and outline[0] == "outline"
                and len(outline[1]) < len(rendered_text)
            ):
                return bom + outline[1], "outline", "symbol outline fallback", sorted(warnings)
            root_replacements = {}
            for symbol in symbols:
                stub = _fallback_replacement(symbol, suffix)
                if stub is not None:
                    root_replacements[symbol.key] = (stub, "outline", "symbol outline fallback")
            if root_replacements:
                replacements = root_replacements
                by_key = {symbol.key: symbol for symbol in symbols}
                rendered_text, actions = apply_replacements(replacements, by_key, extra)

    warnings.sort()
    if not actions:
        return text, None, None, warnings
    if "summarized" in actions:
        action, reason = "summarized", "symbol summary"
    else:
        action, reason = "outline", "symbol outline fallback"
    return bom + rendered_text, action, reason, warnings
