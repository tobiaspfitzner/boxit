"""Unified tree-sitter symbol extraction and AI hybrid summarization."""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .ai import AIConfig, AIError, _parse_symbol_summary_response, _request_json
from .budget import matches_focus
from .languages import (
    ALL_LANGUAGE_SUFFIXES,
    CstNode,
    ExtractedFile,
    LanguageSpec,
    extract_cst_nodes,
    parse_source,
)
from .outline import outline_content

if TYPE_CHECKING:
    from tree_sitter import Node

_CONTAINER_KINDS = frozenset(
    {
        "class",
        "struct",
        "union",
        "enum",
        "interface",
        "trait",
        "impl",
        "namespace",
        "module",
        "record",
    }
)
_NON_SUMMARIZABLE_KINDS = frozenset({"interface", "type", "enum", "export"})
_MAX_SYMBOL_DEPTH = 100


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


def _tokens(chars: int) -> int:
    return (chars + 3) // 4


def _max_cst_depth(nodes: tuple[CstNode, ...]) -> int:
    max_depth = 0
    stack: list[tuple[CstNode, int]] = [(node, 1) for node in nodes]
    while stack:
        node, depth = stack.pop()
        if depth > max_depth:
            max_depth = depth
        if depth > _MAX_SYMBOL_DEPTH:
            return depth
        for child in node.children:
            stack.append((child, depth + 1))
    return max_depth


def _is_unexported_js_expr_wrapper(
    node: CstNode, source_bytes: bytes, spec: LanguageSpec
) -> bool:
    if spec.id not in {"js", "ts"} or node.parent_qualname is not None:
        return False
    if node.kind not in {"function", "class"}:
        return False
    snippet = source_bytes[node.start_byte : min(node.end_byte, node.start_byte + 32)]
    stripped = snippet.lstrip()
    return stripped.startswith((b"const ", b"let ", b"var "))


def _build_symbols(
    nodes: tuple[CstNode, ...],
    source_bytes: bytes,
    relative_path: str,
    focus: tuple[str, ...],
    spec: LanguageSpec,
    *,
    for_summarization: bool,
) -> list[Symbol]:
    def convert(
        cst_nodes: tuple[CstNode, ...], ancestor_focus: bool
    ) -> list[Symbol]:
        result: list[Symbol] = []
        for node in cst_nodes:
            if for_summarization and node.kind in _NON_SUMMARIZABLE_KINDS:
                continue
            if for_summarization and _is_unexported_js_expr_wrapper(
                node, source_bytes, spec
            ):
                continue
            if for_summarization and spec.id != "python" and not node.has_braced_body:
                continue
            if (
                node.body_start_byte is None
                or node.body_end_byte is None
                or node.body_end_byte < node.body_start_byte
            ):
                continue
            own_focus = matches_focus(f"{relative_path} {node.qualname}", focus)
            children = convert(node.children, ancestor_focus or own_focus)
            focused = (
                ancestor_focus
                or own_focus
                or any(child.focused for child in children)
            )
            body_text = source_bytes[node.body_start_byte : node.body_end_byte].decode(
                "utf-8", errors="replace"
            )
            result.append(
                Symbol(
                    path=relative_path,
                    name=node.qualname,
                    kind=node.kind,
                    start=node.start_byte,
                    end=node.end_byte,
                    body_start=node.body_start_byte,
                    body_end=node.body_end_byte,
                    body=body_text,
                    focused=focused,
                    children=children,
                )
            )
        return result

    return convert(nodes, False)


def _extract_cst_symbols(
    path: Path,
    text: str,
    relative_path: str,
    focus: tuple[str, ...],
    *,
    for_summarization: bool,
    raise_on_missing: bool,
) -> tuple[list[Symbol], bytes, LanguageSpec | None, ExtractedFile | None, object | None, str | None]:
    tree, source_bytes, spec, hint = parse_source(path, text)
    if spec is None:
        return [], b"", None, None, None, None
    if tree is None:
        if raise_on_missing and hint:
            raise ValueError(hint)
        return [], b"", spec, None, None, hint

    if for_summarization and spec.id in {"js", "ts"} and ("\u2028" in text or "\u2029" in text):
        raise ValueError("JavaScript line separators require full text")

    extracted = extract_cst_nodes(tree, source_bytes, spec)
    if extracted.has_syntax_error and (spec.id == "python" or not extracted.nodes):
        raise ValueError(f"{spec.display_name} parse failed")
    if _max_cst_depth(extracted.nodes) > _MAX_SYMBOL_DEPTH:
        raise ValueError("symbol nesting too deep")

    symbols = _build_symbols(
        extracted.nodes,
        source_bytes,
        relative_path,
        focus,
        spec,
        for_summarization=for_summarization,
    )
    return symbols, source_bytes, spec, extracted, tree, None


def _python_symbols(
    text: str, relative_path: str, focus: tuple[str, ...]
) -> list[Symbol]:
    symbols, _, _, _, _, _ = _extract_cst_symbols(
        Path(relative_path if relative_path.endswith(".py") else "sample.py"),
        text,
        relative_path,
        focus,
        for_summarization=True,
        raise_on_missing=True,
    )
    return symbols


def _js_symbols(
    text: str, relative_path: str, focus: tuple[str, ...]
) -> list[Symbol]:
    if "\u2028" in text or "\u2029" in text:
        raise ValueError("JavaScript line separators require full text")
    suffix = Path(relative_path).suffix.lower()
    target = Path(relative_path) if suffix in {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".mts", ".cts"} else Path("sample.ts")
    symbols, _, _, _, _, _ = _extract_cst_symbols(
        target,
        text,
        relative_path,
        focus,
        for_summarization=True,
        raise_on_missing=True,
    )
    return symbols


def _walk_symbols(symbols: list[Symbol]):
    for symbol in symbols:
        yield symbol
        yield from _walk_symbols(symbol.children)


def _symbol_details(path: Path, text: str) -> list[dict[str, object]]:
    symbols, source_bytes, spec, _, _, _ = _extract_cst_symbols(
        path,
        text,
        path.as_posix(),
        (),
        for_summarization=False,
        raise_on_missing=True,
    )
    if spec is None or not source_bytes:
        return []

    line_starts = [0]
    for line in source_bytes.splitlines(keepends=True):
        line_starts.append(line_starts[-1] + len(line))

    details: list[dict[str, object]] = []
    for symbol in sorted(_walk_symbols(symbols), key=lambda item: item.start):
        raw_source = source_bytes[symbol.start : symbol.end].decode(
            "utf-8", errors="replace"
        )
        start_line = bisect_right(line_starts, symbol.start)
        end_line = bisect_right(line_starts, max(symbol.start, symbol.end - 1))
        details.append(
            {
                "name": symbol.name,
                "kind": symbol.kind,
                "start_line": start_line,
                "end_line": end_line,
                "est_tokens": _tokens(len(raw_source)),
                "source": raw_source,
            }
        )
    return details


def list_symbols(path: Path, text: str) -> list[dict[str, object]]:
    return [
        {key: value for key, value in detail.items() if key != "source"}
        for detail in _symbol_details(path, text)
    ]


def _symbol_suffix_matches(full_name: str, query: str) -> bool:
    if full_name == query:
        return True
    if full_name.endswith(f".{query}") or full_name.endswith(f"::{query}"):
        return True
    if full_name.startswith("impl ") and full_name.removeprefix("impl ") == query:
        return True
    return False


def extract_symbol(path: Path, text: str, name: str) -> dict[str, object] | None:
    details = _symbol_details(path, text)
    matches = [detail for detail in details if detail["name"] == name]
    if not matches:
        matches = [
            detail
            for detail in details
            if _symbol_suffix_matches(str(detail["name"]), name)
        ]
    if not matches:
        return None
    if len(matches) > 1:
        names = ", ".join(str(detail["name"]) for detail in matches)
        raise ValueError(f"Ambiguous symbol {name!r}; matches: {names}")
    return dict(matches[0])


def _python_top_level_ballast(
    root: Node,
    source_bytes: bytes,
    symbols: list[Symbol],
    minimum_tokens: int,
) -> list[tuple[int, int, str, str, str]]:
    symbol_spans = [(symbol.start, symbol.end) for symbol in _walk_symbols(symbols)]
    replacements: list[tuple[int, int, str, str, str]] = []
    for child in root.named_children:
        ctype = child.type
        if ctype in {
            "import_statement",
            "import_from_statement",
            "future_import_statement",
            "function_definition",
            "async_function_definition",
            "class_definition",
            "decorated_definition",
            "comment",
        }:
            continue
        if ctype == "expression_statement" and len(child.named_children) == 1:
            inner = child.named_children[0]
            if inner.type == "string":
                continue
            if inner.type == "assignment":
                rhs = inner.child_by_field_name("right")
                if rhs is not None:
                    start, end = rhs.start_byte, rhs.end_byte
                else:
                    start, end = child.start_byte, child.end_byte
            else:
                start, end = child.start_byte, child.end_byte
        else:
            start, end = child.start_byte, child.end_byte
        if end <= start or any(
            start < sym_end and end > sym_start for sym_start, sym_end in symbol_spans
        ):
            continue
        if _tokens(end - start) < minimum_tokens:
            continue
        replacements.append((start, end, "...", "outline", "symbol outline fallback"))
    return replacements


def _brace_top_level_ballast(
    root: Node,
    source_bytes: bytes,
    extracted: ExtractedFile,
    symbols: list[Symbol],
    minimum_tokens: int,
) -> list[tuple[int, int, str, str, str]]:
    protected_spans = [
        (symbol.start, symbol.end) for symbol in _walk_symbols(symbols)
    ]
    protected_spans.extend((imp.start_byte, imp.end_byte) for imp in extracted.imports)
    replacements: list[tuple[int, int, str, str, str]] = []
    for child in root.named_children:
        ctype = child.type
        if ctype in {
            "comment",
            "line_comment",
            "block_comment",
            "hash_bang_line",
            "import_statement",
            "preproc_include",
            "use_declaration",
            "package_declaration",
            "import_declaration",
            "using_directive",
        }:
            continue
        start, end = child.start_byte, child.end_byte
        if end <= start or any(
            start < span_end and end > span_start
            for span_start, span_end in protected_spans
        ):
            continue
        if _tokens(end - start) < minimum_tokens:
            continue
        target_decl = child
        if ctype == "export_statement":
            decl = child.child_by_field_name("declaration")
            val = child.child_by_field_name("value")
            if decl is not None and decl.type in {"lexical_declaration", "variable_declaration"}:
                target_decl = decl
            elif val is not None and val.type not in {
                "function",
                "function_expression",
                "generator_function",
                "arrow_function",
                "class",
            }:
                if _tokens(val.end_byte - val.start_byte) >= minimum_tokens:
                    replacements.append(
                        (
                            val.start_byte,
                            val.end_byte,
                            "null",
                            "outline",
                            "symbol outline fallback",
                        )
                    )
                continue
        if target_decl.type in {"lexical_declaration", "variable_declaration"}:
            declarators = [
                c for c in target_decl.named_children if c.type == "variable_declarator"
            ]
            if len(declarators) == 1:
                value = declarators[0].child_by_field_name("value")
                if (
                    value is not None
                    and value.type
                    not in {
                        "function",
                        "function_expression",
                        "generator_function",
                        "arrow_function",
                        "class",
                    }
                    and _tokens(value.end_byte - value.start_byte) >= minimum_tokens
                ):
                    replacements.append(
                        (
                            value.start_byte,
                            value.end_byte,
                            "null",
                            "outline",
                            "symbol outline fallback",
                        )
                    )
                    continue
            continue
        replacements.append((start, end, "/* ... */", "outline", "symbol outline fallback"))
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
        if _tokens(len(symbol.body.encode("utf-8"))) < minimum_tokens:
            if include_small_parents or not symbol.children:
                yield symbol
            else:
                yield from _candidates(
                    symbol.children, minimum_tokens, include_small_parents
                )
            continue
        if symbol.kind not in _CONTAINER_KINDS or not symbol.children:
            yield symbol
            continue
        yield from _candidates(
            symbol.children, minimum_tokens, include_small_parents
        )


def _compact_header(header: str) -> str:
    if any(marker in header for marker in ("`", "/*", "//")):
        return header
    result: list[str] = []
    quote: str | None = None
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


def _brace_header(symbol: Symbol, source_bytes: bytes) -> str:
    raw = source_bytes[symbol.start : symbol.body_start].decode(
        "utf-8", errors="replace"
    )
    header = _compact_header(raw.rstrip())
    if header.endswith("{"):
        header = header[:-1].rstrip()
    return header


def _brace_signature_children(symbol: Symbol, source_bytes: bytes) -> str:
    separator = (
        ""
        if all(
            child.kind in {"function", "class", "method", "constructor", "destructor", "kernel"}
            for child in symbol.children
        )
        else " "
    )
    return separator.join(
        _brace_signature_outline(child, source_bytes) for child in symbol.children
    )


def _brace_signature_outline(symbol: Symbol, source_bytes: bytes) -> str:
    header = _brace_header(symbol, source_bytes)
    if not symbol.children:
        return header + "{}"
    return header + "{" + _brace_signature_children(symbol, source_bytes) + "}"


def _brace_body_from_declaration(
    symbol: Symbol, declaration: str, source_bytes: bytes
) -> str:
    full_decl = source_bytes[symbol.start : symbol.end].decode(
        "utf-8", errors="replace"
    )
    if declaration == full_decl:
        return symbol.body
    header = _brace_header(symbol, source_bytes)
    prefix = header + "{"
    if declaration.startswith(prefix) and declaration.endswith("}"):
        return declaration[len(prefix) : -1]
    return declaration


def _mixed_brace_symbol(
    symbol: Symbol,
    source_bytes: bytes,
    replacements: dict,
    focus: tuple[str, ...],
) -> tuple[str, set[str]]:
    if matches_focus(f"{symbol.path} {symbol.name}", focus):
        return (
            source_bytes[symbol.start : symbol.end].decode("utf-8", errors="replace"),
            set(),
        )
    header = _brace_header(symbol, source_bytes)
    if not symbol.children:
        replacement = replacements.get(symbol.key)
        if replacement is None:
            return header + "{}", set()
        body, action, _ = replacement
        return header + "{" + body + "}", {action}

    parts: list[str] = []
    part_kinds: list[str] = []
    actions: set[str] = set()
    for child in symbol.children:
        if matches_focus(f"{child.path} {child.name}", focus):
            parts.append(
                source_bytes[child.start : child.end].decode("utf-8", errors="replace")
            )
            part_kinds.append(child.kind)
            continue
        replacement = replacements.get(child.key)
        if replacement is not None:
            body, action, _ = replacement
            child_header = _brace_header(child, source_bytes)
            parts.append(child_header + "{" + body + "}")
            part_kinds.append(child.kind)
            actions.add(action)
        elif child.focused:
            mixed, child_actions = _mixed_brace_symbol(
                child, source_bytes, replacements, focus
            )
            parts.append(mixed)
            part_kinds.append(child.kind)
            actions.update(child_actions)
        else:
            parts.append(_brace_signature_outline(child, source_bytes))
            part_kinds.append(child.kind)
    separator = (
        ""
        if all(
            kind in {"function", "class", "method", "constructor", "destructor", "kernel"}
            for kind in part_kinds
        )
        else " "
    )
    return header + "{" + separator.join(parts) + "}", actions


def _apply_mixed_brace_replacements(
    symbols: list[Symbol],
    source_bytes: bytes,
    replacements: dict,
    focus: tuple[str, ...],
) -> None:
    mixed_symbols: list[Symbol] = []

    def collect(items: list[Symbol]) -> None:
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
        mixed, actions = _mixed_brace_symbol(
            symbol, source_bytes, replacements, focus
        )
        body = _brace_body_from_declaration(symbol, mixed, source_bytes)
        if len(body.encode("utf-8")) >= len(symbol.body.encode("utf-8")):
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
        reason = (
            "symbol summary" if action == "summarized" else "symbol outline fallback"
        )
        replacements[symbol.key] = (body, action, reason)


def _summary_marker(symbol: Symbol, summary: dict, lang_id: str) -> str:
    compact = json.dumps(
        summary, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    if lang_id == "python":
        return f'"""@boxit-summary {compact}"""'
    # JSON's \/ escape keeps untrusted values inside the C-style block comment.
    compact = compact.replace("/", "\\/")
    return f"/* @boxit-summary {compact} */"


def _fallback_replacement(symbol: Symbol, lang_id: str) -> str | None:
    outline = "..." if lang_id == "python" else "/* ... */"
    return outline if len(outline.encode("utf-8")) < len(symbol.body.encode("utf-8")) else None


def render_symbols(
    path: Path,
    text: str,
    config: AIConfig,
    focus: tuple[str, ...],
    cache_dir: Path,
    source_root: Path,
) -> tuple[str, str | None, str | None, list[str]]:
    suffix = path.suffix.lower()
    if suffix not in ALL_LANGUAGE_SUFFIXES:
        return text, None, None, []
    relative_path = path.relative_to(source_root).as_posix()
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    if relative_path.lower().endswith(".d.ts"):
        return text, None, None, []
    try:
        symbols, source_bytes, spec, extracted, tree, hint = _extract_cst_symbols(
            path,
            text,
            relative_path,
            focus,
            for_summarization=True,
            raise_on_missing=False,
        )
    except (SyntaxError, ValueError, UnicodeError) as exc:
        return (
            text,
            None,
            None,
            [f"symbol summarization skipped for {relative_path}: {exc}"],
        )

    if spec is None:
        return text, None, None, []
    if tree is None or extracted is None:
        return text, None, None, ([hint] if hint else [])

    lang_id = spec.id
    candidates = list(
        _candidates(
            symbols,
            config.symbol_min_tokens,
            include_small_parents=lang_id != "python",
        )
    )
    try:
        if lang_id == "python":
            extra = _python_top_level_ballast(tree.root_node, source_bytes, symbols, 1)
        else:
            extra = _brace_top_level_ballast(
                tree.root_node, source_bytes, extracted, symbols, 1
            )
    except (SyntaxError, ValueError, TypeError):
        extra = []
    if not candidates and not extra:
        return text, None, None, []

    warnings: list[str] = []
    replacements: dict[tuple[str, str, int], tuple[str, str, str]] = {}
    ai_candidates = [
        symbol
        for symbol in candidates
        if _tokens(len(symbol.body.encode("utf-8"))) >= config.symbol_min_tokens
    ]
    for symbol in candidates:
        if _tokens(len(symbol.body.encode("utf-8"))) >= config.symbol_min_tokens:
            continue
        if symbol.children and lang_id != "python":
            stub = _brace_signature_children(symbol, source_bytes)
        else:
            stub = "..." if lang_id == "python" else ""
        if len(stub.encode("utf-8")) < len(symbol.body.encode("utf-8")):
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
    if ai_candidates:
        with ThreadPoolExecutor(
            max_workers=max(1, min(config.workers, len(ai_candidates)))
        ) as executor:
            futures = {
                executor.submit(summarize, symbol): symbol for symbol in ai_candidates
            }
            for future in as_completed(futures):
                symbol = futures[future]
                try:
                    summary = future.result()
                    marker = _summary_marker(symbol, summary, lang_id)
                    if len(marker.encode("utf-8")) >= len(symbol.body.encode("utf-8")):
                        raise AIError("symbol summary is not shorter")
                    replacements[symbol.key] = (marker, "summarized", "symbol summary")
                    successful += 1
                except Exception as exc:
                    failed = True
                    warnings.append(
                        f"symbol summary failed for {symbol.path} {symbol.name}: {exc}"
                    )
                    outline = _fallback_replacement(symbol, lang_id)
                    if outline is not None:
                        replacements[symbol.key] = (
                            outline,
                            "outline",
                            "symbol outline fallback",
                        )

    def apply_replacements(
        active_replacements: dict, by_key: dict, extra_items=()
    ) -> tuple[str, set[str]]:
        intervals = [
            (
                by_key[key].body_start,
                by_key[key].body_end,
                replacement,
                action,
                reason,
            )
            for key, (replacement, action, reason) in active_replacements.items()
        ]
        intervals.sort(key=lambda item: item[0])
        for left, right in zip(intervals, intervals[1:]):
            if right[0] < left[1]:
                raise ValueError("overlapping symbol replacements")
        accepted = []
        last_end = -1
        symbol_index = 0
        for item in sorted(extra_items, key=lambda entry: entry[0]):
            start, end = item[0], item[1]
            while (
                symbol_index < len(intervals) and intervals[symbol_index][1] <= start
            ):
                symbol_index += 1
            if symbol_index < len(intervals) and end > intervals[symbol_index][0]:
                continue
            if start < last_end:
                continue
            accepted.append(item)
            last_end = end
        intervals.extend(accepted)
        intervals.sort(key=lambda item: item[0], reverse=True)
        rendered = source_bytes
        for start, end, replacement, _, _ in intervals:
            rendered = rendered[:start] + replacement.encode("utf-8") + rendered[end:]
        return rendered.decode("utf-8", errors="replace"), {
            item[3] for item in intervals
        }

    if lang_id != "python":
        _apply_mixed_brace_replacements(symbols, source_bytes, replacements, focus)
        by_key = {symbol.key: symbol for symbol in _walk_symbols(symbols)}
    else:
        by_key = {symbol.key: symbol for symbol in candidates}

    rendered_text, actions = apply_replacements(replacements, by_key, extra)
    source_text = source_bytes.decode("utf-8", errors="replace")
    if failed and successful == 0:
        all_symbols = list(_walk_symbols(symbols))
        has_focused = any(symbol.focused for symbol in all_symbols)
        large_parent = any(
            symbol.children
            and _tokens(len(symbol.body.encode("utf-8"))) >= config.symbol_min_tokens
            for symbol in all_symbols
        )
        if not has_focused and (
            large_parent or len(rendered_text) * 2 > len(source_text)
        ):
            try:
                outline = outline_content(path, source_text)
            except (SyntaxError, ValueError, TypeError):
                outline = None
            if (
                outline is not None
                and outline[0] == "outline"
                and len(outline[1]) < len(rendered_text)
            ):
                return (
                    bom + outline[1],
                    "outline",
                    "symbol outline fallback",
                    sorted(warnings),
                )
            root_replacements = {}
            for symbol in symbols:
                stub = _fallback_replacement(symbol, lang_id)
                if stub is not None:
                    root_replacements[symbol.key] = (
                        stub,
                        "outline",
                        "symbol outline fallback",
                    )
            if root_replacements:
                replacements = root_replacements
                by_key = {symbol.key: symbol for symbol in symbols}
                rendered_text, actions = apply_replacements(
                    replacements, by_key, extra
                )

    warnings.sort()
    if not actions:
        return text, None, None, warnings
    if "summarized" in actions:
        action, reason = "summarized", "symbol summary"
    else:
        action, reason = "outline", "symbol outline fallback"
    return bom + rendered_text, action, reason, warnings
