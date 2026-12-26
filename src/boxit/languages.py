"""Tree-sitter language registry, parser loader, and CST node extractor."""

from __future__ import annotations

import ast
import importlib
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tree_sitter import Node, Parser, Tree


@dataclass(frozen=True, slots=True)
class LanguageSpec:
    """Metadata and tree-sitter binding details for a supported language."""

    id: str
    display_name: str
    extra_name: str
    suffixes: tuple[str, ...]
    module_name: str
    language_attr: str = "language"
    comment_prefix: str = "//"
    body_placeholder: str = "{ ... }"


LANGUAGE_SPECS: tuple[LanguageSpec, ...] = (
    LanguageSpec(
        id="python",
        display_name="Python",
        extra_name="python",
        suffixes=(".py",),
        module_name="tree_sitter_python",
        language_attr="language",
        comment_prefix="#",
        body_placeholder="...",
    ),
    LanguageSpec(
        id="js",
        display_name="JavaScript",
        extra_name="js",
        suffixes=(".js", ".mjs", ".cjs", ".jsx"),
        module_name="tree_sitter_javascript",
        language_attr="language",
        comment_prefix="//",
        body_placeholder="{ ... }",
    ),
    LanguageSpec(
        id="ts",
        display_name="TypeScript",
        extra_name="ts",
        suffixes=(".ts", ".mts", ".cts"),
        module_name="tree_sitter_typescript",
        language_attr="language_typescript",
        comment_prefix="//",
        body_placeholder="{ ... }",
    ),
    LanguageSpec(
        id="ts",
        display_name="TypeScript",
        extra_name="ts",
        suffixes=(".tsx",),
        module_name="tree_sitter_typescript",
        language_attr="language_tsx",
        comment_prefix="//",
        body_placeholder="{ ... }",
    ),
    LanguageSpec(
        id="c",
        display_name="C",
        extra_name="c",
        suffixes=(".c", ".h"),
        module_name="tree_sitter_c",
        language_attr="language",
        comment_prefix="//",
        body_placeholder="{ ... }",
    ),
    LanguageSpec(
        id="cpp",
        display_name="C++",
        extra_name="cpp",
        suffixes=(".cpp", ".cc", ".cxx", ".hpp", ".hh"),
        module_name="tree_sitter_cpp",
        language_attr="language",
        comment_prefix="//",
        body_placeholder="{ ... }",
    ),
    LanguageSpec(
        id="cuda",
        display_name="CUDA",
        extra_name="cuda",
        suffixes=(".cu", ".cuh"),
        module_name="tree_sitter_cuda",
        language_attr="language",
        comment_prefix="//",
        body_placeholder="{ ... }",
    ),
    LanguageSpec(
        id="rust",
        display_name="Rust",
        extra_name="rust",
        suffixes=(".rs",),
        module_name="tree_sitter_rust",
        language_attr="language",
        comment_prefix="//",
        body_placeholder="{ ... }",
    ),
    LanguageSpec(
        id="java",
        display_name="Java",
        extra_name="java",
        suffixes=(".java",),
        module_name="tree_sitter_java",
        language_attr="language",
        comment_prefix="//",
        body_placeholder="{ ... }",
    ),
    LanguageSpec(
        id="csharp",
        display_name="C#",
        extra_name="csharp",
        suffixes=(".cs",),
        module_name="tree_sitter_c_sharp",
        language_attr="language",
        comment_prefix="//",
        body_placeholder="{ ... }",
    ),
)

_SUFFIX_TO_SPEC: dict[str, LanguageSpec] = {
    suffix: spec for spec in LANGUAGE_SPECS for suffix in spec.suffixes
}

ALL_LANGUAGE_SUFFIXES: frozenset[str] = frozenset(_SUFFIX_TO_SPEC)

_DOUBLE_COLON_LANGS = frozenset({"c", "cpp", "cuda", "rust"})
_CONTAINER_KINDS = frozenset(
    {"class", "struct", "union", "enum", "interface", "trait", "impl", "namespace", "module", "record"}
)
_CALLABLE_CONTAINER_KINDS = frozenset(
    {"class", "struct", "union", "interface", "trait", "impl", "record"}
)


def get_spec_for_path(path: Path) -> LanguageSpec | None:
    """Return the :class:`LanguageSpec` matching *path*'s suffix, or ``None``."""
    return _SUFFIX_TO_SPEC.get(Path(path).suffix.lower())


@lru_cache(maxsize=1)
def _installed_languages_cached() -> tuple[str, ...]:
    try:
        tree_sitter = importlib.import_module("tree_sitter")
    except ImportError:
        return ()
    if not hasattr(tree_sitter, "Language") or not hasattr(tree_sitter, "Parser"):
        return ()

    available: set[str] = set()
    for spec in LANGUAGE_SPECS:
        if spec.id in available:
            continue
        try:
            mod = importlib.import_module(spec.module_name)
        except ImportError:
            continue
        if callable(getattr(mod, spec.language_attr, None)):
            available.add(spec.id)
    return tuple(sorted(available))


def installed_languages() -> list[str]:
    """Return a sorted list of importable tree-sitter language IDs."""
    return list(_installed_languages_cached())


def clear_language_cache() -> None:
    """Clear the cached result of :func:`installed_languages`."""
    _installed_languages_cached.cache_clear()


# Expose cache_clear / cache_info on installed_languages for convenience.
installed_languages.cache_clear = clear_language_cache  # type: ignore[attr-defined]
installed_languages.cache_info = _installed_languages_cached.cache_info  # type: ignore[attr-defined]


def _missing_hint(spec: LanguageSpec) -> str:
    return (
        f"hint: {spec.display_name} outline skipped (not installed) — "
        f"install with: uv tool install '.[{spec.extra_name}]'"
    )


def get_parser(path: Path) -> tuple[Parser | None, LanguageSpec | None, str | None]:
    """Return ``(parser, spec, hint)`` for *path* offline without network calls."""
    spec = get_spec_for_path(path)
    if spec is None:
        return None, None, None
    try:
        tree_sitter = importlib.import_module("tree_sitter")
        language_cls = getattr(tree_sitter, "Language")
        parser_cls = getattr(tree_sitter, "Parser")
        mod = importlib.import_module(spec.module_name)
        lang_fn = getattr(mod, spec.language_attr)
        language = language_cls(lang_fn())
        parser = parser_cls(language)
    except (ImportError, AttributeError, TypeError, ValueError):
        return None, spec, _missing_hint(spec)
    return parser, spec, None


def parse_source(
    path: Path, text: str
) -> tuple[Tree | None, bytes, LanguageSpec | None, str | None]:
    """Parse *text* for *path* into a tree-sitter CST.

    Returns ``(tree, source_bytes, spec, hint)``. Any leading UTF-8 BOM
    (``\\ufeff``) is stripped prior to encoding so ``source_bytes`` is the exact
    UTF-8 byte buffer passed to ``parser.parse``. All node byte offsets index
    directly into ``source_bytes`` while preserving 1-based line numbers.
    """
    parser, spec, hint = get_parser(path)
    if parser is None:
        return None, b"", spec, hint
    source_bytes = text.removeprefix("\ufeff").encode("utf-8")
    tree = parser.parse(source_bytes)
    return tree, source_bytes, spec, None


@dataclass(frozen=True, slots=True)
class CstNode:
    """Normalized Concrete Syntax Tree declaration extracted from source bytes."""

    kind: str
    name: str
    qualname: str
    start_byte: int
    end_byte: int
    start_line: int
    end_line: int
    body_start_byte: int | None = None
    body_end_byte: int | None = None
    docstring: str | None = None
    docstring_start_byte: int | None = None
    docstring_end_byte: int | None = None
    parent_qualname: str | None = None
    is_container: bool = False
    has_braced_body: bool = False
    children: tuple[CstNode, ...] = ()


@dataclass(frozen=True, slots=True)
class ExtractedFile:
    """Extracted imports, declaration hierarchy, and syntax status for a file."""

    spec: LanguageSpec
    imports: tuple[CstNode, ...]
    nodes: tuple[CstNode, ...]
    has_syntax_error: bool
    shebang: str | None = None
    shebang_end_byte: int | None = None

    def walk(self) -> Iterator[CstNode]:
        """Yield all declaration nodes in pre-order source traversal."""
        stack = list(reversed(self.nodes))
        while stack:
            node = stack.pop()
            yield node
            for child in reversed(node.children):
                stack.append(child)


def _node_text(node: Node | None, source_bytes: bytes) -> str:
    if node is None:
        return ""
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _line_range(start_byte: int, end_byte: int, start_point: tuple[int, int], end_point: tuple[int, int], source_bytes: bytes) -> tuple[int, int]:
    start_line = start_point[0] + 1
    adjusted_end = end_byte
    while adjusted_end > start_byte and source_bytes[adjusted_end - 1 : adjusted_end] in (b"\n", b"\r"):
        adjusted_end -= 1
    if adjusted_end < end_byte:
        end_line = start_line + source_bytes[start_byte:adjusted_end].count(b"\n")
    elif end_point[1] > 0 or end_point[0] == start_point[0]:
        end_line = end_point[0] + 1
    else:
        end_line = end_point[0]
    return start_line, max(start_line, end_line)


def _trimmed_end_byte(start_byte: int, end_byte: int, source_bytes: bytes) -> int:
    while end_byte > start_byte and source_bytes[end_byte - 1 : end_byte] in (b"\n", b"\r"):
        end_byte -= 1
    return end_byte


def _body_span(body_node: Node | None, source_bytes: bytes) -> tuple[int | None, int | None, bool]:
    if body_node is None:
        return None, None, False
    start = body_node.start_byte
    end = body_node.end_byte
    if (
        end - start >= 2
        and source_bytes[start : start + 1] == b"{"
        and source_bytes[end - 1 : end] == b"}"
    ):
        return start + 1, end - 1, True
    return start, end, False


def _qualname(parent_qualname: str | None, name: str, lang_id: str) -> str:
    if not parent_qualname:
        return name
    sep = "::" if lang_id in _DOUBLE_COLON_LANGS else "."
    return f"{parent_qualname}{sep}{name}"


def _python_docstring(body_node: Node | None, source_bytes: bytes) -> tuple[str | None, int | None, int | None]:
    if body_node is None:
        return None, None, None
    first_stmt = None
    for child in body_node.named_children:
        if child.type == "comment":
            continue
        first_stmt = child
        break
    if first_stmt is None or first_stmt.type != "expression_statement":
        return None, None, None
    named = first_stmt.named_children
    if len(named) != 1 or named[0].type != "string":
        return None, None, None
    str_node = named[0]
    if any(child.type == "interpolation" for child in str_node.named_children):
        return None, None, None
    raw = _node_text(str_node, source_bytes)
    try:
        value = ast.literal_eval(raw)
    except (SyntaxError, ValueError):
        return None, None, None
    if not isinstance(value, str):
        return None, None, None
    return value, str_node.start_byte, str_node.end_byte


def _make_import_node(
    node: Node,
    source_bytes: bytes,
    parent_qualname: str | None,
    lang_id: str,
    kind: str = "import",
) -> CstNode:
    end_byte = _trimmed_end_byte(node.start_byte, node.end_byte, source_bytes)
    start_line, end_line = _line_range(
        node.start_byte, end_byte, node.start_point, node.end_point, source_bytes
    )
    text = source_bytes[node.start_byte : end_byte].decode("utf-8", errors="replace").strip()
    return CstNode(
        kind=kind,
        name=text,
        qualname=_qualname(parent_qualname, text, lang_id),
        start_byte=node.start_byte,
        end_byte=end_byte,
        start_line=start_line,
        end_line=end_line,
        parent_qualname=parent_qualname,
    )


def _c_declarator_name(node: Node | None, source_bytes: bytes) -> str:
    current = node
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        ntype = current.type
        if ntype in {
            "identifier",
            "field_identifier",
            "type_identifier",
            "destructor_name",
            "operator_name",
            "qualified_identifier",
        }:
            return _node_text(current, source_bytes)
        if ntype == "template_function":
            name_child = current.child_by_field_name("name")
            if name_child is not None:
                return _node_text(name_child, source_bytes)
        inner = current.child_by_field_name("declarator")
        if inner is not None:
            current = inner
            continue
        named = current.named_children
        if len(named) == 1:
            current = named[0]
            continue
        break
    return "anonymous"


def _c_has_direct_function_declarator(node: Node) -> bool:
    current = node.child_by_field_name("declarator")
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if current.type == "function_declarator":
            return True
        if current.type == "parenthesized_declarator":
            return False
        current = current.child_by_field_name("declarator")
    return False


def _short_container_name(qualname: str | None) -> str:
    if not qualname:
        return ""
    if "::" in qualname:
        return qualname.rsplit("::", 1)[-1]
    return qualname.rsplit(".", 1)[-1]


def _ts_js_export_kind(node: Node) -> tuple[bool, Node | None]:
    """Return ``(is_reexport, inner_decl_or_value)`` for a JS/TS ``export_statement``."""
    decl = node.child_by_field_name("declaration")
    if decl is not None:
        return False, decl
    value = node.child_by_field_name("value")
    if value is not None:
        return False, value
    for child in node.named_children:
        if child.type in {
            "export_clause",
            "namespace_export",
        }:
            return True, None
        if child.type in {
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
        }:
            return False, child
    # `export * from "..."` or `export type * from "..."` without export_clause
    if any(child.type == "string" for child in node.named_children):
        return True, None
    return False, None


def _js_ts_variable_callable(
    decl_node: Node, source_bytes: bytes
) -> tuple[str, str, Node | None] | None:
    """If *decl_node* declares a single arrow/function/class expression, return ``(kind, name, value_node)``."""
    declarators = [c for c in decl_node.named_children if c.type == "variable_declarator"]
    if len(declarators) != 1:
        return None
    declarator = declarators[0]
    name_node = declarator.child_by_field_name("name")
    value_node = declarator.child_by_field_name("value")
    if name_node is None or value_node is None:
        return None
    if name_node.type not in {"identifier", "property_identifier"}:
        return None
    name = _node_text(name_node, source_bytes)
    vtype = value_node.type
    if vtype == "arrow_function":
        return "arrow_function", name, value_node
    if vtype in {"function", "function_expression", "generator_function"}:
        return "function", name, value_node
    if vtype == "class":
        return "class", name, value_node
    return None


def _rust_attr_start(siblings: list[Node], idx: int) -> tuple[int, tuple[int, int]]:
    """Walk backwards across contiguous Rust ``attribute_item`` siblings."""
    node = siblings[idx]
    start_byte = node.start_byte
    start_point = node.start_point
    cursor = idx - 1
    while cursor >= 0:
        prev = siblings[cursor]
        if prev.type == "attribute_item":
            start_byte = prev.start_byte
            start_point = prev.start_point
            cursor -= 1
            continue
        if prev.type in {"line_comment", "block_comment"}:
            # Skip comments between attributes, but only adopt attribute_items if found.
            lookback = cursor - 1
            while lookback >= 0 and siblings[lookback].type in {"line_comment", "block_comment"}:
                lookback -= 1
            if lookback >= 0 and siblings[lookback].type == "attribute_item":
                cursor = lookback
                continue
        break
    return start_byte, start_point


def _csharp_body_node(node: Node) -> tuple[Node | None, bool]:
    """Return ``(body_node, is_arrow_expr)`` for C# methods/constructors/local functions."""
    body = node.child_by_field_name("body")
    if body is not None:
        return body, False
    for child in node.named_children:
        if child.type == "arrow_expression_clause":
            named = child.named_children
            return (named[-1] if named else child), True
    return None, False


def extract_cst_nodes(tree: Tree, source_bytes: bytes, spec: LanguageSpec) -> ExtractedFile:
    """Extract normalized CST declarations and imports iteratively from *tree*.

    The traversal is iterative (linear in CST size) so deeply nested files never
    hit Python's recursion limit.
    """
    root: Node = getattr(tree, "root_node", tree)
    has_syntax_error = bool(getattr(root, "has_error", False))
    imports: list[CstNode] = []
    top_nodes: list[CstNode] = []

    shebang: str | None = None
    shebang_end_byte: int | None = None
    if source_bytes.startswith(b"#!"):
        nl = source_bytes.find(b"\n")
        end = len(source_bytes) if nl < 0 else nl
        end = _trimmed_end_byte(0, end, source_bytes)
        shebang = source_bytes[:end].decode("utf-8", errors="replace")
        shebang_end_byte = end

    lang_id = spec.id

    # Stack items:
    # ("enter", ts_node, outer_node_override, start_byte_override, start_point_override,
    #  parent_qualname, container_kind, target_buf)
    # ("exit", partial_kwargs, children_buf, target_buf)
    stack: list[tuple[Any, ...]] = []

    def push_children(
        children: list[Node],
        parent_qualname: str | None,
        container_kind: str | None,
        target_buf: list[CstNode],
    ) -> None:
        for idx in range(len(children) - 1, -1, -1):
            child = children[idx]
            start_b = child.start_byte
            start_pt = child.start_point
            if lang_id == "rust" and child.type in {
                "function_item",
                "function_signature_item",
                "struct_item",
                "enum_item",
                "trait_item",
                "impl_item",
                "mod_item",
                "type_item",
                "macro_definition",
            }:
                start_b, start_pt = _rust_attr_start(children, idx)
            stack.append(
                ("enter", child, None, start_b, start_pt, parent_qualname, container_kind, target_buf)
            )

    push_children(list(root.children), None, None, top_nodes)

    while stack:
        frame = stack.pop()
        if frame[0] == "exit":
            _, meta, children_buf, target_buf = frame
            target_buf.append(CstNode(**meta, children=tuple(children_buf)))
            continue

        _, node, outer, start_byte, start_point, parent_qualname, container_kind, target_buf = frame
        outer_node = outer or node
        end_byte = outer_node.end_byte
        end_point = outer_node.end_point
        ntype = node.type

        # Skip comment / trivia / missing nodes quickly.
        if ntype in {"comment", "line_comment", "block_comment", "hash_bang_line"} or node.is_missing:
            continue
        if lang_id == "rust" and ntype == "attribute_item":
            continue

        # --- Language-specific unwrapping of wrapper nodes ---
        if lang_id == "python" and ntype == "decorated_definition":
            inner = node.child_by_field_name("definition")
            if inner is not None:
                stack.append(
                    ("enter", inner, outer_node, start_byte, start_point, parent_qualname, container_kind, target_buf)
                )
            continue

        if lang_id in {"js", "ts"} and ntype == "export_statement":
            is_reexport, inner = _ts_js_export_kind(node)
            if is_reexport:
                imports.append(_make_import_node(outer_node, source_bytes, parent_qualname, lang_id))
                continue
            if inner is not None:
                stack.append(
                    ("enter", inner, outer_node, start_byte, start_point, parent_qualname, container_kind, target_buf)
                )
                continue
            # `export default <expr>;` without declaration -> record as export node if non-empty
            start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
            target_buf.append(
                CstNode(
                    kind="export",
                    name="default",
                    qualname=_qualname(parent_qualname, "default", lang_id),
                    start_byte=start_byte,
                    end_byte=end_byte,
                    start_line=start_line,
                    end_line=end_line,
                    parent_qualname=parent_qualname,
                )
            )
            continue

        if lang_id == "ts" and ntype == "ambient_declaration":
            inner = None
            for child in node.named_children:
                if child.type in {
                    "function_signature",
                    "class_declaration",
                    "abstract_class_declaration",
                    "interface_declaration",
                    "type_alias_declaration",
                    "enum_declaration",
                    "internal_module",
                    "module",
                    "lexical_declaration",
                    "variable_declaration",
                }:
                    inner = child
                    break
            if inner is not None:
                stack.append(
                    ("enter", inner, outer_node, start_byte, start_point, parent_qualname, container_kind, target_buf)
                )
            continue

        if lang_id in {"cpp", "cuda"} and ntype == "template_declaration":
            inner = None
            for child in node.named_children:
                if child.type not in {
                    "template_parameter_list",
                    "requires_clause",
                    "comment",
                    "ERROR",
                }:
                    inner = child
                    break
            if inner is not None:
                stack.append(
                    ("enter", inner, outer_node, start_byte, start_point, parent_qualname, container_kind, target_buf)
                )
                continue

        # --- Imports / Includes / Using / Package ---
        if lang_id == "csharp" and ntype == "file_scoped_namespace_declaration":
            name_node = node.child_by_field_name("name")
            ns_name = _node_text(name_node, source_bytes) or "anonymous"
            semi_node = next((c for c in node.children if c.type == ";"), None)
            header_end = semi_node.end_byte if semi_node is not None else (
                name_node.end_byte if name_node is not None else end_byte
            )
            h_start_line, h_end_line = _line_range(
                start_byte, header_end, start_point,
                semi_node.end_point if semi_node is not None else (name_node.end_point if name_node is not None else end_point),
                source_bytes,
            )
            header_text = source_bytes[start_byte:header_end].decode("utf-8", errors="replace").strip()
            imports.append(
                CstNode(
                    kind="import",
                    name=header_text,
                    qualname=_qualname(parent_qualname, header_text, lang_id),
                    start_byte=start_byte,
                    end_byte=header_end,
                    start_line=h_start_line,
                    end_line=h_end_line,
                    parent_qualname=parent_qualname,
                )
            )
            ns_qualname = _qualname(parent_qualname, ns_name, lang_id)
            body_children = [
                c for c in node.children if c.start_byte >= header_end
            ]
            if body_children:
                push_children(body_children, ns_qualname, "namespace", target_buf)
            continue

        if (
            (lang_id == "python" and ntype in {"import_statement", "import_from_statement", "future_import_statement"})
            or (lang_id in {"js", "ts"} and ntype in {"import_statement", "import_alias"})
            or (lang_id in {"c", "cpp", "cuda"} and ntype in {"preproc_include", "import_declaration"})
            or (lang_id == "rust" and ntype in {"use_declaration", "extern_crate_declaration"})
            or (lang_id == "java" and ntype in {"import_declaration", "package_declaration"})
            or (lang_id == "csharp" and ntype == "using_directive")
        ):
            imports.append(_make_import_node(outer_node, source_bytes, parent_qualname, lang_id))
            continue

        # --- Declarations ---
        extracted: dict[str, Any] | None = None
        recurse_node: Node | None = None
        next_container_kind: str | None = None

        if lang_id == "python":
            if ntype == "class_definition":
                name = _node_text(node.child_by_field_name("name"), source_bytes) or "anonymous"
                body = node.child_by_field_name("body")
                b_start, b_end, braced = _body_span(body, source_bytes)
                doc, d_start, d_end = _python_docstring(body, source_bytes)
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": "class",
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "body_start_byte": b_start,
                    "body_end_byte": b_end,
                    "docstring": doc,
                    "docstring_start_byte": d_start,
                    "docstring_end_byte": d_end,
                    "parent_qualname": parent_qualname,
                    "is_container": True,
                    "has_braced_body": braced,
                }
                recurse_node = body
                next_container_kind = "class"
            elif ntype == "function_definition":
                name = _node_text(node.child_by_field_name("name"), source_bytes) or "anonymous"
                body = node.child_by_field_name("body")
                b_start, b_end, braced = _body_span(body, source_bytes)
                doc, d_start, d_end = _python_docstring(body, source_bytes)
                qname = _qualname(parent_qualname, name, lang_id)
                kind = "method" if container_kind in _CALLABLE_CONTAINER_KINDS else "function"
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": kind,
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "body_start_byte": b_start,
                    "body_end_byte": b_end,
                    "docstring": doc,
                    "docstring_start_byte": d_start,
                    "docstring_end_byte": d_end,
                    "parent_qualname": parent_qualname,
                    "is_container": False,
                    "has_braced_body": braced,
                }
                recurse_node = body
                next_container_kind = kind
            elif ntype == "type_alias_statement":
                left = node.child_by_field_name("left") or (node.named_children[0] if node.named_children else None)
                name = _node_text(left, source_bytes) or "anonymous"
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": "type",
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "parent_qualname": parent_qualname,
                }

        elif lang_id in {"js", "ts"}:
            if ntype in {"class_declaration", "abstract_class_declaration", "class"}:
                name_node = node.child_by_field_name("name")
                name = _node_text(name_node, source_bytes) or ("default" if outer is not None else "anonymous")
                body = node.child_by_field_name("body")
                b_start, b_end, braced = _body_span(body, source_bytes)
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": "class",
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "body_start_byte": b_start,
                    "body_end_byte": b_end,
                    "parent_qualname": parent_qualname,
                    "is_container": True,
                    "has_braced_body": braced,
                }
                recurse_node = body
                next_container_kind = "class"
            elif ntype in {"interface_declaration", "enum_declaration", "internal_module", "module"}:
                kind_map = {
                    "interface_declaration": "interface",
                    "enum_declaration": "enum",
                    "internal_module": "namespace",
                    "module": "namespace",
                }
                kind = kind_map[ntype]
                name = _node_text(node.child_by_field_name("name"), source_bytes) or "anonymous"
                body = node.child_by_field_name("body")
                b_start, b_end, braced = _body_span(body, source_bytes)
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": kind,
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "body_start_byte": b_start,
                    "body_end_byte": b_end,
                    "parent_qualname": parent_qualname,
                    "is_container": body is not None,
                    "has_braced_body": braced,
                }
                recurse_node = body
                next_container_kind = kind
            elif ntype in {
                "function_declaration",
                "generator_function_declaration",
                "function_signature",
                "function",
                "function_expression",
                "generator_function",
            }:
                if ntype in {"function", "function_expression", "generator_function"} and outer is None:
                    # Only treat anonymous/expression functions as declarations when directly exported.
                    pass
                else:
                    name_node = node.child_by_field_name("name")
                    name = _node_text(name_node, source_bytes) or ("default" if outer is not None else "anonymous")
                    body = node.child_by_field_name("body")
                    b_start, b_end, braced = _body_span(body, source_bytes)
                    qname = _qualname(parent_qualname, name, lang_id)
                    start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                    extracted = {
                        "kind": "function",
                        "name": name,
                        "qualname": qname,
                        "start_byte": start_byte,
                        "end_byte": end_byte,
                        "start_line": start_line,
                        "end_line": end_line,
                        "body_start_byte": b_start,
                        "body_end_byte": b_end,
                        "parent_qualname": parent_qualname,
                        "is_container": False,
                        "has_braced_body": braced,
                    }
                    recurse_node = body
                    next_container_kind = "function"
            elif ntype == "arrow_function" and outer is not None:
                body = node.child_by_field_name("body")
                b_start, b_end, braced = _body_span(body, source_bytes)
                qname = _qualname(parent_qualname, "default", lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": "arrow_function",
                    "name": "default",
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "body_start_byte": b_start,
                    "body_end_byte": b_end,
                    "parent_qualname": parent_qualname,
                    "is_container": False,
                    "has_braced_body": braced,
                }
                recurse_node = body
                next_container_kind = "arrow_function"
            elif (
                ntype in {"method_definition", "method_signature", "abstract_method_signature"}
                and container_kind in _CALLABLE_CONTAINER_KINDS
            ):
                name = _node_text(node.child_by_field_name("name"), source_bytes) or "anonymous"
                kind = "constructor" if name == "constructor" else "method"
                body = node.child_by_field_name("body")
                b_start, b_end, braced = _body_span(body, source_bytes)
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": kind,
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "body_start_byte": b_start,
                    "body_end_byte": b_end,
                    "parent_qualname": parent_qualname,
                    "is_container": False,
                    "has_braced_body": braced,
                }
                recurse_node = body
                next_container_kind = kind
            elif (
                ntype in {"field_definition", "public_field_definition"}
                and container_kind in _CALLABLE_CONTAINER_KINDS
            ):
                prop = node.child_by_field_name("property") or node.child_by_field_name("name")
                val = node.child_by_field_name("value")
                if prop is not None and val is not None and val.type in {
                    "arrow_function",
                    "function",
                    "function_expression",
                    "generator_function",
                }:
                    name = _node_text(prop, source_bytes) or "anonymous"
                    kind = "arrow_function" if val.type == "arrow_function" else "method"
                    body = val.child_by_field_name("body")
                    b_start, b_end, braced = _body_span(body, source_bytes)
                    qname = _qualname(parent_qualname, name, lang_id)
                    start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                    extracted = {
                        "kind": kind,
                        "name": name,
                        "qualname": qname,
                        "start_byte": start_byte,
                        "end_byte": end_byte,
                        "start_line": start_line,
                        "end_line": end_line,
                        "body_start_byte": b_start,
                        "body_end_byte": b_end,
                        "parent_qualname": parent_qualname,
                        "is_container": False,
                        "has_braced_body": braced,
                    }
                    recurse_node = body
                    next_container_kind = kind
            elif ntype in {"lexical_declaration", "variable_declaration"}:
                info = _js_ts_variable_callable(node, source_bytes)
                if info is not None:
                    kind, name, value_node = info
                    body = value_node.child_by_field_name("body") if value_node is not None else None
                    b_start, b_end, braced = _body_span(body, source_bytes)
                    qname = _qualname(parent_qualname, name, lang_id)
                    start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                    extracted = {
                        "kind": kind,
                        "name": name,
                        "qualname": qname,
                        "start_byte": start_byte,
                        "end_byte": end_byte,
                        "start_line": start_line,
                        "end_line": end_line,
                        "body_start_byte": b_start,
                        "body_end_byte": b_end,
                        "parent_qualname": parent_qualname,
                        "is_container": kind == "class",
                        "has_braced_body": braced,
                    }
                    recurse_node = body
                    next_container_kind = kind
            elif ntype == "type_alias_declaration":
                name = _node_text(node.child_by_field_name("name"), source_bytes) or "anonymous"
                val = node.child_by_field_name("value")
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": "type",
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "body_start_byte": val.start_byte if val is not None else None,
                    "body_end_byte": val.end_byte if val is not None else None,
                    "parent_qualname": parent_qualname,
                }

        elif lang_id in {"c", "cpp", "cuda"}:
            if ntype == "namespace_definition":
                body = node.child_by_field_name("body")
                if body is not None:
                    name = _node_text(node.child_by_field_name("name"), source_bytes) or "(anonymous)"
                    b_start, b_end, braced = _body_span(body, source_bytes)
                    qname = _qualname(parent_qualname, name, lang_id)
                    start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                    extracted = {
                        "kind": "namespace",
                        "name": name,
                        "qualname": qname,
                        "start_byte": start_byte,
                        "end_byte": end_byte,
                        "start_line": start_line,
                        "end_line": end_line,
                        "body_start_byte": b_start,
                        "body_end_byte": b_end,
                        "parent_qualname": parent_qualname,
                        "is_container": True,
                        "has_braced_body": braced,
                    }
                    recurse_node = body
                    next_container_kind = "namespace"
            elif ntype in {"class_specifier", "struct_specifier", "union_specifier", "enum_specifier"}:
                body = node.child_by_field_name("body")
                if body is not None:
                    kind_map = {
                        "class_specifier": "class",
                        "struct_specifier": "struct",
                        "union_specifier": "union",
                        "enum_specifier": "enum",
                    }
                    kind = kind_map[ntype]
                    name = _node_text(node.child_by_field_name("name"), source_bytes) or "anonymous"
                    b_start, b_end, braced = _body_span(body, source_bytes)
                    qname = _qualname(parent_qualname, name, lang_id)
                    start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                    extracted = {
                        "kind": kind,
                        "name": name,
                        "qualname": qname,
                        "start_byte": start_byte,
                        "end_byte": end_byte,
                        "start_line": start_line,
                        "end_line": end_line,
                        "body_start_byte": b_start,
                        "body_end_byte": b_end,
                        "parent_qualname": parent_qualname,
                        "is_container": True,
                        "has_braced_body": braced,
                    }
                    recurse_node = body if kind != "enum" else None
                    next_container_kind = kind
            elif ntype == "type_definition":
                type_node = node.child_by_field_name("type")
                if (
                    type_node is not None
                    and type_node.type in {"struct_specifier", "union_specifier", "enum_specifier", "class_specifier"}
                    and type_node.child_by_field_name("body") is not None
                ):
                    body = type_node.child_by_field_name("body")
                    decl_node = node.child_by_field_name("declarator")
                    name = (
                        _node_text(type_node.child_by_field_name("name"), source_bytes)
                        or _c_declarator_name(decl_node, source_bytes)
                    )
                    kind_map = {
                        "class_specifier": "class",
                        "struct_specifier": "struct",
                        "union_specifier": "union",
                        "enum_specifier": "enum",
                    }
                    kind = kind_map[type_node.type]
                    b_start, b_end, braced = _body_span(body, source_bytes)
                    qname = _qualname(parent_qualname, name, lang_id)
                    start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                    extracted = {
                        "kind": kind,
                        "name": name,
                        "qualname": qname,
                        "start_byte": start_byte,
                        "end_byte": end_byte,
                        "start_line": start_line,
                        "end_line": end_line,
                        "body_start_byte": b_start,
                        "body_end_byte": b_end,
                        "parent_qualname": parent_qualname,
                        "is_container": True,
                        "has_braced_body": braced,
                    }
                    recurse_node = body if kind != "enum" else None
                    next_container_kind = kind
                else:
                    decl_node = node.child_by_field_name("declarator")
                    name = _c_declarator_name(decl_node, source_bytes)
                    qname = _qualname(parent_qualname, name, lang_id)
                    start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                    extracted = {
                        "kind": "type",
                        "name": name,
                        "qualname": qname,
                        "start_byte": start_byte,
                        "end_byte": end_byte,
                        "start_line": start_line,
                        "end_line": end_line,
                        "parent_qualname": parent_qualname,
                    }
            elif ntype == "alias_declaration":
                name = _node_text(node.child_by_field_name("name"), source_bytes) or "anonymous"
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": "type",
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "parent_qualname": parent_qualname,
                }
            elif ntype == "function_definition":
                declarator = node.child_by_field_name("declarator")
                name = _c_declarator_name(declarator, source_bytes)
                body = node.child_by_field_name("body")
                if body is not None and body.type != "compound_statement":
                    b_start, b_end, braced = None, None, False
                else:
                    b_start, b_end, braced = _body_span(body, source_bytes)
                short_name = _short_container_name(name)
                parent_short = _short_container_name(parent_qualname)
                is_cuda_kernel = False
                if lang_id == "cuda":
                    header_end = body.start_byte if body is not None else end_byte
                    header_bytes = source_bytes[start_byte:header_end]
                    is_cuda_kernel = b"__global__" in header_bytes
                if is_cuda_kernel:
                    kind = "kernel"
                elif short_name.startswith("~"):
                    kind = "destructor"
                elif (
                    container_kind in _CALLABLE_CONTAINER_KINDS
                    and short_name == parent_short
                    and node.child_by_field_name("type") is None
                ):
                    kind = "constructor"
                elif container_kind in _CALLABLE_CONTAINER_KINDS or "::" in name:
                    kind = "method"
                else:
                    kind = "function"
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": kind,
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "body_start_byte": b_start,
                    "body_end_byte": b_end,
                    "parent_qualname": parent_qualname,
                    "is_container": False,
                    "has_braced_body": braced,
                }
                recurse_node = body if body is not None and body.type == "compound_statement" else None
                next_container_kind = kind
            elif ntype in {"declaration", "field_declaration"} and _c_has_direct_function_declarator(node):
                declarator = node.child_by_field_name("declarator")
                name = _c_declarator_name(declarator, source_bytes)
                kind = "method" if container_kind in _CALLABLE_CONTAINER_KINDS else "function"
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": kind,
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "parent_qualname": parent_qualname,
                }

        elif lang_id == "rust":
            if ntype in {"struct_item", "enum_item", "trait_item", "mod_item"}:
                kind_map = {
                    "struct_item": "struct",
                    "enum_item": "enum",
                    "trait_item": "trait",
                    "mod_item": "module",
                }
                kind = kind_map[ntype]
                name = _node_text(node.child_by_field_name("name"), source_bytes) or "anonymous"
                body = node.child_by_field_name("body")
                b_start, b_end, braced = _body_span(body, source_bytes)
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                is_container = braced
                extracted = {
                    "kind": kind,
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "body_start_byte": b_start if braced else None,
                    "body_end_byte": b_end if braced else None,
                    "parent_qualname": parent_qualname,
                    "is_container": is_container,
                    "has_braced_body": braced,
                }
                recurse_node = body if kind in {"trait", "module"} and braced else None
                next_container_kind = kind
            elif ntype == "impl_item":
                trait_node = node.child_by_field_name("trait")
                type_node = node.child_by_field_name("type")
                trait_name = _node_text(trait_node, source_bytes)
                type_name = _node_text(type_node, source_bytes) or "anonymous"
                name = f"impl {trait_name} for {type_name}" if trait_name else f"impl {type_name}"
                body = node.child_by_field_name("body")
                b_start, b_end, braced = _body_span(body, source_bytes)
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": "impl",
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "body_start_byte": b_start,
                    "body_end_byte": b_end,
                    "parent_qualname": parent_qualname,
                    "is_container": True,
                    "has_braced_body": braced,
                }
                recurse_node = body
                next_container_kind = "impl"
            elif ntype in {"function_item", "function_signature_item"}:
                name = _node_text(node.child_by_field_name("name"), source_bytes) or "anonymous"
                body = node.child_by_field_name("body")
                b_start, b_end, braced = _body_span(body, source_bytes)
                kind = "method" if container_kind in {"impl", "trait"} else "function"
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": kind,
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "body_start_byte": b_start,
                    "body_end_byte": b_end,
                    "parent_qualname": parent_qualname,
                    "is_container": False,
                    "has_braced_body": braced,
                }
                recurse_node = body
                next_container_kind = kind
            elif ntype == "type_item":
                name = _node_text(node.child_by_field_name("name"), source_bytes) or "anonymous"
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": "type",
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "parent_qualname": parent_qualname,
                }
            elif ntype == "macro_definition":
                name = _node_text(node.child_by_field_name("name"), source_bytes) or "anonymous"
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": "macro",
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "parent_qualname": parent_qualname,
                }

        elif lang_id == "java":
            if ntype in {
                "class_declaration",
                "interface_declaration",
                "enum_declaration",
                "record_declaration",
                "annotation_type_declaration",
            }:
                kind_map = {
                    "class_declaration": "class",
                    "interface_declaration": "interface",
                    "enum_declaration": "enum",
                    "record_declaration": "record",
                    "annotation_type_declaration": "interface",
                }
                kind = kind_map[ntype]
                name = _node_text(node.child_by_field_name("name"), source_bytes) or "anonymous"
                body = node.child_by_field_name("body")
                b_start, b_end, braced = _body_span(body, source_bytes)
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": kind,
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "body_start_byte": b_start,
                    "body_end_byte": b_end,
                    "parent_qualname": parent_qualname,
                    "is_container": body is not None,
                    "has_braced_body": braced,
                }
                recurse_node = body
                next_container_kind = kind
            elif ntype in {"method_declaration", "constructor_declaration", "compact_constructor_declaration"}:
                name = _node_text(node.child_by_field_name("name"), source_bytes) or "anonymous"
                kind = "method" if ntype == "method_declaration" else "constructor"
                body = node.child_by_field_name("body")
                b_start, b_end, braced = _body_span(body, source_bytes)
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": kind,
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "body_start_byte": b_start,
                    "body_end_byte": b_end,
                    "parent_qualname": parent_qualname,
                    "is_container": False,
                    "has_braced_body": braced,
                }
                recurse_node = body
                next_container_kind = kind

        elif lang_id == "csharp":
            if ntype in {
                "namespace_declaration",
                "class_declaration",
                "struct_declaration",
                "interface_declaration",
                "record_declaration",
                "enum_declaration",
            }:
                kind_map = {
                    "namespace_declaration": "namespace",
                    "class_declaration": "class",
                    "struct_declaration": "struct",
                    "interface_declaration": "interface",
                    "record_declaration": "record",
                    "enum_declaration": "enum",
                }
                kind = kind_map[ntype]
                name = _node_text(node.child_by_field_name("name"), source_bytes) or "anonymous"
                body = node.child_by_field_name("body")
                b_start, b_end, braced = _body_span(body, source_bytes)
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": kind,
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "body_start_byte": b_start,
                    "body_end_byte": b_end,
                    "parent_qualname": parent_qualname,
                    "is_container": body is not None,
                    "has_braced_body": braced,
                }
                recurse_node = body if kind != "enum" else None
                next_container_kind = kind
            elif ntype in {
                "method_declaration",
                "local_function_statement",
                "constructor_declaration",
                "destructor_declaration",
            }:
                raw_name = _node_text(node.child_by_field_name("name"), source_bytes) or "anonymous"
                if ntype == "constructor_declaration":
                    kind, name = "constructor", raw_name
                elif ntype == "destructor_declaration":
                    kind = "destructor"
                    name = raw_name if raw_name.startswith("~") else f"~{raw_name}"
                elif ntype == "local_function_statement":
                    kind, name = "function", raw_name
                else:
                    kind, name = "method", raw_name
                body, is_arrow = _csharp_body_node(node)
                if is_arrow and body is not None:
                    b_start, b_end, braced = body.start_byte, body.end_byte, False
                else:
                    b_start, b_end, braced = _body_span(body, source_bytes)
                qname = _qualname(parent_qualname, name, lang_id)
                start_line, end_line = _line_range(start_byte, end_byte, start_point, end_point, source_bytes)
                extracted = {
                    "kind": kind,
                    "name": name,
                    "qualname": qname,
                    "start_byte": start_byte,
                    "end_byte": end_byte,
                    "start_line": start_line,
                    "end_line": end_line,
                    "body_start_byte": b_start,
                    "body_end_byte": b_end,
                    "parent_qualname": parent_qualname,
                    "is_container": False,
                    "has_braced_body": braced,
                }
                recurse_node = body if not is_arrow else None
                next_container_kind = kind

        if extracted is not None:
            children_buf: list[CstNode] = []
            stack.append(("exit", extracted, children_buf, target_buf))
            if recurse_node is not None:
                push_children(
                    list(recurse_node.children),
                    extracted["qualname"],
                    next_container_kind,
                    children_buf,
                )
            continue

        # Non-declaration node (e.g. control flow block, linkage_specification, module):
        # descend transparently to find nested declarations or imports.
        if node.children:
            push_children(list(node.children), parent_qualname, container_kind, target_buf)

    return ExtractedFile(
        spec=spec,
        imports=tuple(imports),
        nodes=tuple(top_nodes),
        has_syntax_error=has_syntax_error,
        shebang=shebang,
        shebang_end_byte=shebang_end_byte,
    )


__all__ = [
    "ALL_LANGUAGE_SUFFIXES",
    "CstNode",
    "ExtractedFile",
    "LANGUAGE_SPECS",
    "LanguageSpec",
    "clear_language_cache",
    "extract_cst_nodes",
    "get_parser",
    "get_spec_for_path",
    "installed_languages",
    "parse_source",
]
