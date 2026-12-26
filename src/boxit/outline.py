"""Unified tree-sitter code outlining across all supported languages."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from .languages import (
    ALL_LANGUAGE_SUFFIXES,
    CstNode,
    ExtractedFile,
    extract_cst_nodes,
    parse_source,
)

if TYPE_CHECKING:
    from tree_sitter import Node

JS_TS_SUFFIXES = frozenset(
    {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".mts", ".cts"}
)
OUTLINE_SUFFIXES = ALL_LANGUAGE_SUFFIXES

NOT_SHORTER_REASON = (
    "fallback to full: processed output larger than or equal to original"
)
PARSE_ERROR_REASON = "fallback to full: outline parse failed"
NO_DECLARATIONS_REASON = "fallback to full: no supported outline declarations"
UNSUPPORTED_REASON = "fallback to full: unsupported Python structure"
_MAX_ERROR_BYTE_RATIO = 0.35

_PY_CONTROL_CONTAINERS = frozenset(
    {
        "if_statement",
        "try_statement",
        "with_statement",
        "for_statement",
        "while_statement",
        "match_statement",
    }
)
_PY_PROTECTED_DECLS = frozenset(
    {
        "import_statement",
        "import_from_statement",
        "class_definition",
        "function_definition",
        "decorated_definition",
    }
)
_JS_TS_DECL_TYPES = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "function_signature",
        "class_declaration",
        "abstract_class_declaration",
        "interface_declaration",
        "type_alias_declaration",
        "enum_declaration",
        "internal_module",
        "module",
        "ambient_declaration",
        "lexical_declaration",
        "variable_declaration",
        "class",
        "function",
        "function_expression",
        "generator_function",
        "arrow_function",
    }
)


def outline_content(path: Path, text: str) -> tuple[str, str, str | None] | None:
    """Return an outlined version of *text* for *path*, or ``None`` if unsupported."""
    tree, source_bytes, spec, hint = parse_source(path, text)
    if spec is None:
        return None
    if tree is None:
        return "included", text, hint

    extracted = extract_cst_nodes(tree, source_bytes, spec)
    if _is_unrecoverable_parse_error(tree.root_node, source_bytes, extracted):
        return "included", text, PARSE_ERROR_REASON

    if spec.id == "python":
        return _python_outline(text, tree.root_node, source_bytes, extracted)
    if spec.id in {"js", "ts"}:
        return _js_ts_outline(text, tree.root_node, source_bytes, spec.display_name)
    return _brace_cst_outline(text, source_bytes, extracted)


def _error_spans(root: Node) -> tuple[bool, list[tuple[int, int]]]:
    """Return ``(root_is_unusable, outermost_error_byte_spans)`` iteratively."""
    if root.type == "ERROR" or root.is_missing:
        return True, [(root.start_byte, root.end_byte)]
    spans: list[tuple[int, int]] = []
    stack: list[Node] = [root]
    while stack:
        node = stack.pop()
        if node.type == "ERROR":
            spans.append((node.start_byte, node.end_byte))
            continue
        stack.extend(node.children)
    return False, spans


def _uncovered_error_bytes(
    error_spans: list[tuple[int, int]], extracted: ExtractedFile
) -> int:
    """Return bytes inside ERROR spans not recovered as valid declarations."""
    recovered: list[tuple[int, int]] = [
        (imp.start_byte, imp.end_byte) for imp in extracted.imports
    ]
    for node in extracted.walk():
        if not node.is_container and node.body_start_byte is not None:
            recovered.append((node.start_byte, node.end_byte))
    recovered.sort()

    merged_recovered: list[tuple[int, int]] = []
    for start, end in recovered:
        if merged_recovered and start <= merged_recovered[-1][1]:
            prev_start, prev_end = merged_recovered[-1]
            merged_recovered[-1] = (prev_start, max(prev_end, end))
        else:
            merged_recovered.append((start, end))

    total = 0
    for err_start, err_end in error_spans:
        span_len = max(1, err_end - err_start)
        covered = 0
        for rec_start, rec_end in merged_recovered:
            if rec_end <= err_start:
                continue
            if rec_start >= err_end:
                break
            covered += min(err_end, rec_end) - max(err_start, rec_start)
        total += max(0, span_len - covered)
    return total


def _has_collapsible_declaration(extracted: ExtractedFile) -> bool:
    for node in extracted.walk():
        if not node.is_container and node.has_braced_body and node.body_start_byte is not None:
            return True
        if (
            node.is_container
            and not node.children
            and node.has_braced_body
            and node.body_start_byte is not None
            and node.body_end_byte is not None
            and (node.body_end_byte - node.body_start_byte) > 240
        ):
            return True
    return False


def _is_unrecoverable_parse_error(
    root: Node, source_bytes: bytes, extracted: ExtractedFile
) -> bool:
    if not extracted.has_syntax_error:
        return False
    if extracted.spec.id == "python":
        return True
    root_bad, error_spans = _error_spans(root)
    if root_bad:
        return True
    if not extracted.nodes and not extracted.imports:
        return True
    error_bytes = _uncovered_error_bytes(error_spans, extracted)
    if error_bytes / max(1, len(source_bytes)) > _MAX_ERROR_BYTE_RATIO:
        return True
    if error_spans and not extracted.imports and not _has_collapsible_declaration(extracted):
        return True
    return False


def _decode(source_bytes: bytes, start: int, end: int) -> str:
    return source_bytes[start:end].decode("utf-8", errors="replace")


def _line_indent(source_bytes: bytes, byte_pos: int) -> str:
    line_start = source_bytes.rfind(b"\n", 0, byte_pos) + 1
    prefix = source_bytes[line_start:byte_pos]
    return prefix.decode("utf-8", errors="replace") if prefix.strip(b" \t") == b"" else ""


def _python_has_unsupported_nesting(root: Node, source_bytes: bytes) -> bool:
    """Detect module- or class-level conditional/loop imports or declarations."""
    stack: list[tuple[Node, bool]] = [(root, True)]
    while stack:
        node, allowed_scope = stack.pop()
        for child in node.named_children:
            ctype = child.type
            if ctype in {"function_definition", "async_function_definition"}:
                continue
            if ctype == "decorated_definition":
                if not allowed_scope:
                    return True
                for inner in child.named_children:
                    if inner.type == "class_definition":
                        body = inner.child_by_field_name("body")
                        if body is not None:
                            stack.append((body, True))
                continue
            if ctype == "class_definition":
                if not allowed_scope:
                    return True
                body = child.child_by_field_name("body")
                if body is not None:
                    stack.append((body, True))
                continue
            if ctype in {"import_statement", "import_from_statement"}:
                if not allowed_scope:
                    return True
                continue
            if ctype == "if_statement":
                cond = child.child_by_field_name("condition")
                if cond is not None and _decode(
                    source_bytes, cond.start_byte, cond.end_byte
                ).strip() in {"TYPE_CHECKING", "typing.TYPE_CHECKING"}:
                    continue
                stack.append((child, False))
                continue
            if ctype in _PY_CONTROL_CONTAINERS:
                stack.append((child, False))
                continue
            if ctype in _PY_PROTECTED_DECLS and not allowed_scope:
                return True
            if ctype in {"block", "elif_clause", "else_clause", "except_clause", "finally_clause", "case_clause"}:
                stack.append((child, allowed_scope))
    return False


def _python_doc_literal(docstring: str) -> str:
    first_line = next(
        (line.strip() for line in docstring.splitlines() if line.strip()),
        "",
    )
    if not first_line:
        return ""
    if '"""' not in first_line and not first_line.endswith('"'):
        return f'"""{first_line}"""'
    return repr(first_line)


def _render_python_node(
    node: CstNode, source_bytes: bytes, lines: list[str]
) -> None:
    indent = _line_indent(source_bytes, node.start_byte)
    if node.kind == "type":
        raw = _decode(source_bytes, node.start_byte, node.end_byte).strip()
        lines.append(f"{indent}{raw}")
        return

    body_start = node.body_start_byte if node.body_start_byte is not None else node.end_byte
    head = _decode(source_bytes, node.start_byte, body_start).rstrip()
    doc_literal = _python_doc_literal(node.docstring) if node.docstring else ""

    if node.is_container:
        if not doc_literal and not node.children:
            if "\n" in head:
                lines.append(f"{indent}{head}\n{indent}    ...")
            else:
                lines.append(f"{indent}{head} ...")
            return
        lines.append(f"{indent}{head}")
        if doc_literal:
            lines.append(f"{indent}    {doc_literal}")
        if node.children:
            for child in node.children:
                _render_python_node(child, source_bytes, lines)
        elif not doc_literal:
            lines.append(f"{indent}    ...")
        return

    if doc_literal or "\n" in head:
        parts = [f"{indent}{head}"]
        if doc_literal:
            parts.append(f"{indent}    {doc_literal}")
        parts.append(f"{indent}    ...")
        lines.append("\n".join(parts))
    else:
        lines.append(f"{indent}{head}\n{indent}    ...")


def _python_outline(
    text: str,
    root: Node,
    source_bytes: bytes,
    extracted: ExtractedFile,
) -> tuple[str, str, str | None]:
    if _python_has_unsupported_nesting(root, source_bytes):
        return "included", text, UNSUPPORTED_REASON

    top_imports = [imp for imp in extracted.imports if imp.parent_qualname is None]
    items: list[tuple[int, str, CstNode]] = [
        (imp.start_byte, "import", imp) for imp in top_imports
    ]
    items.extend((node.start_byte, "node", node) for node in extracted.nodes)
    items.sort(key=lambda entry: entry[0])

    if not items:
        return "included", text, NO_DECLARATIONS_REASON

    parts: list[str] = []
    if extracted.shebang:
        parts.append(extracted.shebang)

    for _, kind, item in items:
        if kind == "import":
            parts.append(_decode(source_bytes, item.start_byte, item.end_byte).strip())
        else:
            _render_python_node(item, source_bytes, parts)

    outline = "\n".join(parts)
    if not outline.strip():
        return "included", text, NO_DECLARATIONS_REASON
    if len(outline) >= len(text):
        return "included", text, NOT_SHORTER_REASON
    return "outline", outline, "Python tree-sitter outline"


def _js_ts_equals_byte(node: Node, source_bytes: bytes) -> int | None:
    for child in node.children:
        if not child.is_named and source_bytes[child.start_byte : child.end_byte] == b"=":
            return child.end_byte
    return None


def _js_ts_arrow_byte(node: Node, source_bytes: bytes) -> int | None:
    for child in node.children:
        if not child.is_named and source_bytes[child.start_byte : child.end_byte] == b"=>":
            return child.end_byte
    return None


def _js_ts_format_declaration(
    outer_start: int,
    outer_end: int,
    decl: Node,
    source_bytes: bytes,
    *,
    exported: bool,
) -> str | None:
    dtype = decl.type
    if dtype == "ambient_declaration":
        inner = next(
            (c for c in decl.named_children if c.type in _JS_TS_DECL_TYPES),
            None,
        )
        if inner is not None:
            return _js_ts_format_declaration(
                outer_start, outer_end, inner, source_bytes, exported=True
            )
        return _decode(source_bytes, outer_start, outer_end).strip()

    if dtype in {
        "class_declaration",
        "abstract_class_declaration",
        "class",
        "interface_declaration",
        "enum_declaration",
        "internal_module",
        "module",
    }:
        if dtype == "internal_module" and not exported:
            return None
        body = decl.child_by_field_name("body")
        if body is None:
            for child in decl.named_children:
                if child.type in {"class_body", "interface_body", "object_type", "enum_body", "statement_block"}:
                    body = child
                    break
        if body is None:
            return _decode(source_bytes, outer_start, outer_end).strip()
        head = _decode(source_bytes, outer_start, body.start_byte).rstrip()
        return f"{head} {{ ... }}"

    if dtype in {
        "function_declaration",
        "generator_function_declaration",
        "function",
        "function_expression",
        "generator_function",
    }:
        body = decl.child_by_field_name("body")
        if body is None:
            return _decode(source_bytes, outer_start, outer_end).strip()
        head = _decode(source_bytes, outer_start, body.start_byte).rstrip()
        return f"{head} {{ ... }}"

    if dtype == "function_signature":
        return _decode(source_bytes, outer_start, outer_end).strip()

    if dtype == "type_alias_declaration":
        eq_end = _js_ts_equals_byte(decl, source_bytes)
        if eq_end is None:
            return _decode(source_bytes, outer_start, outer_end).strip()
        head = _decode(source_bytes, outer_start, eq_end).rstrip()
        return f"{head} ...;"

    if dtype == "arrow_function":
        body = decl.child_by_field_name("body")
        arrow_end = _js_ts_arrow_byte(decl, source_bytes)
        if body is not None and body.type == "statement_block":
            head = _decode(source_bytes, outer_start, body.start_byte).rstrip()
            return f"{head} {{ ... }}"
        if arrow_end is not None:
            head = _decode(source_bytes, outer_start, arrow_end).rstrip()
            return f"{head} ...;"
        return _decode(source_bytes, outer_start, outer_end).strip()

    if dtype in {"lexical_declaration", "variable_declaration"}:
        declarators = [c for c in decl.named_children if c.type == "variable_declarator"]
        if len(declarators) == 1:
            declarator = declarators[0]
            value = declarator.child_by_field_name("value")
            if value is not None:
                if value.type == "arrow_function":
                    body = value.child_by_field_name("body")
                    arrow_end = _js_ts_arrow_byte(value, source_bytes)
                    if body is not None and body.type == "statement_block":
                        head = _decode(source_bytes, outer_start, body.start_byte).rstrip()
                        return f"{head} {{ ... }}"
                    if arrow_end is not None:
                        head = _decode(source_bytes, outer_start, arrow_end).rstrip()
                        return f"{head} ...;"
                if value.type in {
                    "function",
                    "function_expression",
                    "generator_function",
                    "class",
                }:
                    body = value.child_by_field_name("body")
                    if body is not None:
                        head = _decode(source_bytes, outer_start, body.start_byte).rstrip()
                        return f"{head} {{ ... }}"
        if not exported:
            return None
        if len(declarators) == 1:
            eq_end = _js_ts_equals_byte(declarators[0], source_bytes)
            if eq_end is not None:
                head = _decode(source_bytes, outer_start, eq_end).rstrip()
                return f"{head} ...;"
        return _decode(source_bytes, outer_start, outer_end).strip()

    return None


def _js_ts_outline(
    text: str,
    root: Node,
    source_bytes: bytes,
    display_name: str,
) -> tuple[str, str, str | None]:
    shebang: str | None = None
    parts: list[str] = []

    for child in root.named_children:
        ctype = child.type
        if ctype == "hash_bang_line":
            shebang = _decode(source_bytes, child.start_byte, child.end_byte).strip()
            continue

        if ctype == "import_statement":
            parts.append(_decode(source_bytes, child.start_byte, child.end_byte).strip())
            continue

        if ctype == "export_statement":
            decl = child.child_by_field_name("declaration")
            value = child.child_by_field_name("value")
            if decl is None and value is None:
                decl = next(
                    (c for c in child.named_children if c.type in _JS_TS_DECL_TYPES),
                    None,
                )
            if decl is not None:
                rendered = _js_ts_format_declaration(
                    child.start_byte,
                    child.end_byte,
                    decl,
                    source_bytes,
                    exported=True,
                )
                if rendered:
                    parts.append(rendered)
                continue
            if value is not None and value.type in _JS_TS_DECL_TYPES:
                rendered = _js_ts_format_declaration(
                    child.start_byte,
                    child.end_byte,
                    value,
                    source_bytes,
                    exported=True,
                )
                if rendered:
                    parts.append(rendered)
                continue
            # Re-exports (`export { ... } from ...`, `export * ...`) and `export default <expr>`
            parts.append(_decode(source_bytes, child.start_byte, child.end_byte).strip())
            continue

        if ctype in _JS_TS_DECL_TYPES:
            rendered = _js_ts_format_declaration(
                child.start_byte,
                child.end_byte,
                child,
                source_bytes,
                exported=False,
            )
            if rendered:
                parts.append(rendered)

    if not parts:
        return "included", text, NO_DECLARATIONS_REASON

    if shebang:
        parts.insert(0, shebang)

    outline = "\n".join(parts)
    if len(outline) >= len(text):
        return "included", text, NOT_SHORTER_REASON
    return "outline", outline, f"{display_name} tree-sitter outline"


def _collect_brace_replacements(
    node: CstNode, source_bytes: bytes, replacements: list[tuple[int, int, bytes]]
) -> None:
    """Collect non-overlapping braced-body replacements inside *node*."""
    if not node.is_container:
        if (
            node.has_braced_body
            and node.body_start_byte is not None
            and node.body_end_byte is not None
        ):
            open_brace = node.body_start_byte - 1
            close_brace = node.body_end_byte + 1
            ws_start = open_brace
            while ws_start > node.start_byte and source_bytes[ws_start - 1 : ws_start] in (
                b" ",
                b"\t",
                b"\r",
                b"\n",
            ):
                ws_start -= 1
            replacements.append((ws_start, close_brace, b" { ... }"))
        return

    if node.children:
        for child in node.children:
            _collect_brace_replacements(child, source_bytes, replacements)
    elif (
        node.has_braced_body
        and node.body_start_byte is not None
        and node.body_end_byte is not None
        and (node.body_end_byte - node.body_start_byte) > 240
    ):
        open_brace = node.body_start_byte - 1
        close_brace = node.body_end_byte + 1
        ws_start = open_brace
        while ws_start > node.start_byte and source_bytes[ws_start - 1 : ws_start] in (
            b" ",
            b"\t",
            b"\r",
            b"\n",
        ):
            ws_start -= 1
        replacements.append((ws_start, close_brace, b" { ... }"))


def _render_brace_node(node: CstNode, source_bytes: bytes) -> str:
    replacements: list[tuple[int, int, bytes]] = []
    _collect_brace_replacements(node, source_bytes, replacements)
    if not replacements:
        return _decode(source_bytes, node.start_byte, node.end_byte).strip()

    replacements.sort(key=lambda item: item[0])
    chunks: list[bytes] = []
    cursor = node.start_byte
    for start, end, placeholder in replacements:
        if start < cursor or end > node.end_byte:
            continue
        chunks.append(source_bytes[cursor:start])
        chunks.append(placeholder)
        cursor = end
    chunks.append(source_bytes[cursor : node.end_byte])
    return b"".join(chunks).decode("utf-8", errors="replace").strip()


def _brace_cst_outline(
    text: str,
    source_bytes: bytes,
    extracted: ExtractedFile,
) -> tuple[str, str, str | None]:
    top_imports = [imp for imp in extracted.imports if imp.parent_qualname is None]
    items: list[tuple[int, str, CstNode]] = [
        (imp.start_byte, "import", imp) for imp in top_imports
    ]
    items.extend((node.start_byte, "node", node) for node in extracted.nodes)
    items.sort(key=lambda entry: entry[0])

    if not items:
        return "included", text, NO_DECLARATIONS_REASON

    parts: list[str] = []
    if extracted.shebang:
        parts.append(extracted.shebang)

    for _, kind, item in items:
        if kind == "import":
            parts.append(_decode(source_bytes, item.start_byte, item.end_byte).strip())
        else:
            parts.append(_render_brace_node(item, source_bytes))

    outline = "\n".join(parts)
    if not outline.strip():
        return "included", text, NO_DECLARATIONS_REASON
    if len(outline) >= len(text):
        return "included", text, NOT_SHORTER_REASON
    return "outline", outline, f"{extracted.spec.display_name} tree-sitter outline"
