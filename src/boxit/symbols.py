from __future__ import annotations

import ast
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

from .ai import AIConfig, AIError, _extract_content, _request_json
from .budget import matches_focus
from .outline import (
    JS_TS_SUFFIXES,
    OUTLINE_SUFFIXES,
    _DECL_RE,
    _contains_declaration_keyword,
    _delimiter_info,
    _find_arrow_outline,
    _find_top_level,
    _find_type_assignment_outline,
    _has_jsx,
    _has_top_level_comma_outline,
    _import_export_end,
    _keyword_at,
    _mask_js,
    _outline_statement_end,
    _static_import,
    _skip_space,
    _statement_end,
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


def _js_callable(
    masked: str,
    match: re.Match[str],
    kind: str,
    pairs: dict[int, int],
    depths: list[int],
) -> tuple[int, int, int] | None:
    if kind == "class":
        opening = _find_top_level(masked, match.end(), "{", depths)
        if opening < 0 or opening not in pairs:
            raise ValueError("missing class body")
        return opening + 1, pairs[opening], pairs[opening] + 1

    opening_paren = _find_top_level(masked, match.end(), "(", depths)
    if opening_paren < 0 or opening_paren not in pairs:
        raise ValueError("missing function parameters")
    after_params = pairs[opening_paren] + 1
    next_index = _skip_space(masked, after_params)
    if next_index < len(masked) and masked[next_index] == "{":
        opening = next_index
    else:
        opening = _find_top_level(masked, after_params, "{", depths)
    if opening < 0 or opening not in pairs:
        return None
    between = masked[after_params : opening + 1]
    if re.match(r"\s*:\s*\{", between):
        raise ValueError("unsupported return type")
    declaration_end = _statement_end(masked, opening, depths)
    second_open = _find_top_level(
        masked, pairs[opening] + 1, "{", depths, declaration_end
    )
    if second_open >= 0:
        raise ValueError("unsupported return type")
    return opening + 1, pairs[opening], pairs[opening] + 1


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
        raise ValueError("multiple declarators are unsupported")
    assignment = _find_type_assignment_outline(
        masked, match.end(), statement_end, depths
    )
    if assignment < 0:
        return None
    arrow = _find_arrow_outline(masked, assignment + 1, statement_end, depths)
    if arrow < 0:
        return None
    body = _skip_space(masked, arrow + 2)
    if body >= statement_end or masked[body] != "{":
        raise ValueError("expression arrow body is unsupported")
    if body not in pairs:
        raise ValueError("unbalanced arrow body")
    closing = pairs[body]
    end = closing + 1
    if end < len(masked) and masked[end] == ";":
        end += 1
    next_index = _skip_space(masked, end)
    if next_index < statement_end and masked[next_index] == ",":
        raise ValueError("multiple declarators are unsupported")
    return body + 1, closing, end


def _js_symbols(text: str, relative_path: str, focus: tuple[str, ...]) -> list[Symbol]:
    # shortcut: conservative JS/TS subset; extend the scanner for unsupported nested syntax.
    if "\u2028" in text or "\u2029" in text:
        raise ValueError("JavaScript line separators require full text")
    masked = _mask_js(text)
    if Path(relative_path).suffix.lower() in {".jsx", ".tsx"} and _has_jsx(masked):
        raise ValueError("JSX requires full text")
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
            if _keyword_at(masked, index, "import") and _static_import(masked, index):
                index = _import_export_end(masked, index, relative_depths)
                continue
            if is_export:
                next_index = _skip_space(masked, index + len("export"))
                if next_index < len(masked) and masked[next_index] in "{*":
                    index = _import_export_end(masked, index, relative_depths)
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
                if is_export:
                    raise ValueError("unsupported export")
                statement_end = _statement_end(masked, index, relative_depths)
                if _contains_declaration_keyword(masked, index, statement_end):
                    raise ValueError("unsupported JavaScript/TypeScript structure")
                index = max(statement_end, index + 1)
                continue

            kind = match.group("kind") if not method else "method"
            if kind in {"interface", "type"}:
                index = _statement_end(masked, index, relative_depths)
                continue
            if kind in {"const", "let", "var"}:
                parsed_arrow = _js_arrow(masked, match, pairs, relative_depths)
                if parsed_arrow is None:
                    index = _outline_statement_end(
                        masked, relative_depths, index, match.end(), "variable"
                    )
                    continue
                body_start, body_end, symbol_end = parsed_arrow
                short_name = _declaration_name(text, match, kind)
            else:
                parsed = _js_callable(masked, match, kind, pairs, relative_depths)
                if parsed is None:
                    index = _statement_end(masked, index, relative_depths)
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


def _candidates(symbols: list[Symbol], minimum_tokens: int):
    for symbol in symbols:
        if not symbol.children and not symbol.focused and _tokens(len(symbol.body)) >= minimum_tokens:
            yield symbol
        else:
            yield from _candidates(symbol.children, minimum_tokens)


def _valid_summary(value: object) -> bool:
    return (
        isinstance(value, dict)
        and isinstance(value.get("role"), str)
        and bool(value["role"].strip())
        and isinstance(value.get("calls"), list)
        and all(isinstance(item, str) for item in value["calls"])
        and isinstance(value.get("risks"), list)
        and all(isinstance(item, str) for item in value["risks"])
    )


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
    try:
        if suffix == ".py":
            symbols = _python_symbols(source_text, relative_path, focus)
        elif suffix in JS_TS_SUFFIXES:
            symbols = _js_symbols(source_text, relative_path, focus)
        else:
            return text, None, None, []
    except (SyntaxError, ValueError, UnicodeError) as exc:
        return text, None, None, [f"symbol summarization skipped for {relative_path}: {exc}"]

    candidates = list(_candidates(symbols, config.symbol_min_tokens))
    if not candidates:
        return text, None, None, []

    warnings: list[str] = []
    replacements: dict[tuple[str, str, int], tuple[str, str, str]] = {}

    def summarize(symbol: Symbol) -> dict:
        body_hash = hashlib.sha256(symbol.body.encode("utf-8")).hexdigest()
        cache_material = json.dumps(
            [symbol.path, symbol.name, body_hash, config.model],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        cache_key = hashlib.sha256(cache_material.encode("utf-8")).hexdigest()

        def validate(response: object) -> bool:
            try:
                value = json.loads(_extract_content(response))
                return _valid_summary(value)
            except Exception:
                return False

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
        value = json.loads(_extract_content(response))
        if not _valid_summary(value):
            raise AIError("invalid symbol summary")
        return {
            "role": value["role"],
            "calls": value["calls"],
            "risks": value["risks"],
        }

    with ThreadPoolExecutor(max_workers=max(1, min(config.workers, len(candidates)))) as executor:
        futures = {executor.submit(summarize, symbol): symbol for symbol in candidates}
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                summary = future.result()
                marker = _summary_marker(symbol, summary, suffix)
                if len(marker) >= len(symbol.body):
                    raise AIError("symbol summary is not shorter")
                replacements[symbol.key] = (marker, "summarized", "symbol summary")
            except Exception as exc:
                warnings.append(f"symbol summary failed for {symbol.path} {symbol.name}: {exc}")
                outline = _fallback_replacement(symbol, suffix)
                if outline is not None:
                    replacements[symbol.key] = (outline, "outline", "symbol outline fallback")

    warnings.sort()
    by_key = {symbol.key: symbol for symbol in candidates}
    ordered = sorted(
        replacements.items(), key=lambda item: by_key[item[0]].body_start, reverse=True
    )
    if suffix == ".py":
        rendered = source_text.encode("utf-8")
        for key, (replacement, _, _) in ordered:
            symbol = by_key[key]
            rendered = rendered[: symbol.body_start] + replacement.encode("utf-8") + rendered[symbol.body_end :]
        rendered_text = rendered.decode("utf-8")
    else:
        rendered_text = source_text
        for key, (replacement, _, _) in ordered:
            symbol = by_key[key]
            rendered_text = rendered_text[: symbol.body_start] + replacement + rendered_text[symbol.body_end :]

    if not replacements:
        return text, None, None, warnings
    actions = {action for _, action, _ in replacements.values()}
    if "summarized" in actions:
        action, reason = "summarized", "symbol summary"
    else:
        action, reason = "outline", "symbol outline fallback"
    return bom + rendered_text, action, reason, warnings
