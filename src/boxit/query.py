from __future__ import annotations

import os
import re
import time
from pathlib import Path, PureWindowsPath

from .config import PackConfig, load_config
from .languages import ALL_LANGUAGE_SUFFIXES
from .outline import OUTLINE_SUFFIXES
from .packager import (
    _absolute_root,
    _apply_budget,
    _collect_files,
    _exclude_spec,
    _filesystem_case_insensitive,
    _is_hard_excluded_name,
    _is_system_root_alias,
    _is_secret,
    _is_text,
    _media_type,
    _negation_can_reinclude,
    _process_file,
    _read_text,
)
from .symbols import extract_symbol, list_symbols
from .tokens import count_exact_tokens, estimate_tokens

_DATA_SUFFIXES = frozenset({".json", ".csv", ".xlsx", ".parquet"})
_EXTRACT_SUFFIXES = frozenset({".ipynb", ".pdf", ".docx"})
_READ_MODES = frozenset({"auto", "outline", "full", "schema", "schema+sample"})
_ROUTINE_MESSAGES = (
    "skipped generated/VCS directory",
    "skipped generated file",
    "skipped by exclude rules",
    "skipped previous boxit bundle",
)
_IMPORTANT_WARNING = re.compile(
    r"secret|error|invalid json|budget|symlink|\bai\b|failed|\bhint:", re.IGNORECASE
)


def split_routine_warnings(warnings: list[str]) -> tuple[list[str], list[str]]:
    """Return ``(important_warnings, routine_skips)`` without hiding real errors."""
    important: list[str] = []
    routine: list[str] = []
    seen_hints: set[str] = set()
    for warning in warnings:
        if warning.startswith("hint:"):
            if warning in seen_hints:
                continue
            seen_hints.add(warning)
            important.append(warning)
        elif _is_routine_warning(warning):
            routine.append(warning)
        else:
            important.append(warning)
    return important, routine


def _is_routine_warning(warning: str) -> bool:
    # A path containing one of these words is kept important as well; failing
    # closed is safer than suppressing a warning because of its filename.
    if warning.startswith("hint:") or _IMPORTANT_WARNING.search(warning):
        return False
    for message in _ROUTINE_MESSAGES:
        suffix = f": {message}"
        if warning == message or warning.endswith(suffix):
            prefix = warning[: -len(suffix)] if warning.endswith(suffix) else ""
            if prefix and _is_secret(Path(prefix.rstrip("/"))):
                return False
            return True
    return False


def _root_paths(root: Path) -> tuple[Path, Path]:
    raw = Path(root).expanduser()
    if not raw.is_dir():
        raise ValueError(f"project root is not a directory: {raw}")
    absolute = _absolute_root(raw, "project root")
    resolved = absolute.resolve()
    if not resolved.is_dir():
        raise ValueError(f"project root is not a directory: {raw}")
    return absolute, resolved


def _load_config(root: Path) -> PackConfig:
    config_dir = root / ".boxit"
    if config_dir.is_symlink():
        raise ValueError("project config directory must not be a symlink")
    return load_config(root)


def _cache_paths(config: PackConfig) -> tuple[Path, ...]:
    paths = [Path(".boxit/cache")]
    custom = Path(config.ai.cache_dir)
    if custom not in paths:
        paths.append(custom)
    return tuple(paths)


def _path_in_cache(
    path: str, cache_paths: tuple[Path, ...], *, case_insensitive: bool = False
) -> bool:
    candidate = Path(path.rstrip("/"))
    if case_insensitive:
        candidate = Path(candidate.as_posix().casefold())
        cache_paths = tuple(
            Path(cache.as_posix().casefold()) for cache in cache_paths
        )
    return any(candidate == cache or cache in candidate.parents for cache in cache_paths)


def _warning_in_cache(
    warning: str, cache_paths: tuple[Path, ...], *, case_insensitive: bool = False
) -> bool:
    if case_insensitive:
        warning = warning.casefold()
    for cache in cache_paths:
        prefix = cache.as_posix()
        if case_insensitive:
            prefix = prefix.casefold()
        if warning == prefix or warning.startswith((f"{prefix}/", f"{prefix}: ")):
            return True
    return False


def _has_parent_traversal(path: Path, raw: str) -> bool:
    return ".." in path.parts or ".." in PureWindowsPath(raw).parts


def _check_symlink_components(base: Path, relative: Path) -> None:
    current = base
    if current.is_symlink() and not _is_system_root_alias(current):
        raise ValueError(f"symlink path component is not allowed: {current}")
    for part in relative.parts:
        current = current / part
        if current.is_symlink() and not _is_system_root_alias(current):
            raise ValueError(f"symlink path component is not allowed: {current}")


def _confine_path(
    root_absolute: Path, root: Path, target: str | Path
) -> tuple[Path, str]:
    raw = os.fspath(target)
    if "\x00" in raw:
        raise ValueError("target contains a NUL byte")
    candidate_input = Path(target).expanduser()
    windows = PureWindowsPath(raw)
    if _has_parent_traversal(candidate_input, raw):
        raise ValueError("target must not contain '..' path components")

    case_insensitive = _filesystem_case_insensitive(root)
    if candidate_input.is_absolute() or windows.is_absolute() or windows.drive:
        if windows.drive and not candidate_input.is_absolute():
            raise ValueError("target must stay inside the project root")
        candidate = Path(os.path.abspath(os.fspath(candidate_input)))
        anchor = Path(candidate.anchor)
        _check_symlink_components(anchor, candidate.relative_to(anchor))
    else:
        candidate = root / candidate_input
        _check_symlink_components(root, candidate_input)

    resolved = candidate.resolve()
    try:
        relative = resolved.relative_to(root)
    except ValueError as exc:
        if not case_insensitive:
            raise ValueError("target must stay inside the project root") from exc
        try:
            relative = Path(
                os.path.relpath(
                    os.fspath(resolved).casefold(), os.fspath(root).casefold()
                )
            )
        except ValueError:
            raise ValueError("target must stay inside the project root") from exc
        if relative.is_absolute() or (
            relative.parts and relative.parts[0] == os.pardir
        ):
            raise ValueError("target must stay inside the project root") from exc
    if relative == Path(".") or not relative.parts:
        raise ValueError("target must name a file inside the project root")
    if not resolved.is_file():
        raise ValueError(f"target is not a regular file: {target}")
    return resolved, relative.as_posix()


def _is_excluded(
    relative: str, spec, negations: tuple, *, case_insensitive: bool = False
) -> bool:
    if spec is None:
        return False
    if case_insensitive:
        relative = relative.casefold()
    parts = relative.split("/")
    for index in range(1, len(parts)):
        directory = "/".join(parts[:index])
        if spec.match_file(f"{directory}/") and not _negation_can_reinclude(
            negations, directory
        ):
            return True
    return bool(spec.match_file(relative))


def _resolve_read_path(
    root: Path, target: str | Path, use_gitignore: bool
) -> tuple[Path, str, PackConfig]:
    root_absolute, root_resolved = _root_paths(root)
    config = _load_config(root_resolved)
    case_insensitive = _filesystem_case_insensitive(root_resolved)
    path, relative = _confine_path(root_absolute, root_resolved, target)
    relative_path = Path(relative)
    for part in relative_path.parts:
        if _is_secret(Path(part)):
            raise ValueError(f"secret-like file is not readable: {relative}")
        if _is_hard_excluded_name(part, case_insensitive=case_insensitive):
            raise ValueError(f"hard-excluded path is not readable: {relative}")
    if _path_in_cache(
        relative, _cache_paths(config), case_insensitive=case_insensitive
    ):
        raise ValueError(f"AI cache path is not readable: {relative}")

    spec, negations = _exclude_spec(
        root_resolved,
        use_gitignore,
        config.exclude,
        case_insensitive=case_insensitive,
    )
    if _is_excluded(
        relative, spec, negations, case_insensitive=case_insensitive
    ):
        raise ValueError(f"path is excluded by gitignore/config rules: {relative}")
    return path, relative, config


def _scan_mode(
    root: Path,
    output: Path,
    config: PackConfig,
    code_mode: str,
    use_gitignore: bool,
    exact: bool,
    encoding: str,
    focus: tuple[str, ...] = (),
    budget: int | None = None,
    data_mode: str | None = None,
    sample_size: int | None = None,
) -> tuple[
    list[tuple[str, str, int]],
    list[str],
    float,
    int | None,
    float | None,
]:
    cache_paths = _cache_paths(config)
    case_insensitive = _filesystem_case_insensitive(root)
    exclude = config.exclude
    for cache in cache_paths[1:]:
        exclude += (
            cache.as_posix(),
            f"{cache.as_posix()}/",
            f"{cache.as_posix()}/**",
        )
    started = time.perf_counter()
    results, warnings = _collect_files(
        root,
        output,
        config.data_mode if data_mode is None else data_mode,
        config.sample_size if sample_size is None else sample_size,
        use_gitignore,
        exclude,
        code_mode,
        budget,
        focus,
        root / ".boxit/cache",
        case_insensitive=case_insensitive,
    )
    if budget is not None:
        results, warnings = _apply_budget(results, warnings, budget, focus)
    results = [
        result
        for result in results
        if not _path_in_cache(
            result.path, cache_paths, case_insensitive=case_insensitive
        )
    ]
    warnings = [
        warning
        for warning in warnings
        if not (
            _warning_in_cache(
                warning, cache_paths, case_insensitive=case_insensitive
            )
            and _is_routine_warning(warning)
        )
    ]
    entries = [
        (result.path, result.content, estimate_tokens(result.content))
        for result in results
        if result.content is not None
    ]
    est_ms = (time.perf_counter() - started) * 1000

    exact_total: int | None = None
    exact_ms: float | None = None
    if exact:
        exact_started = time.perf_counter()
        exact_total = 0
        for _, content, _ in entries:
            exact_total += count_exact_tokens(content, encoding)
        exact_ms = (time.perf_counter() - exact_started) * 1000
    return entries, warnings, est_ms, exact_total, exact_ms


def _mode_summary(
    entries: list[tuple[str, str, int]],
    warnings: list[str],
    est_ms: float,
    exact_total: int | None,
    exact_ms: float | None,
    full_tokens: dict[str, int],
) -> dict[str, object]:
    ranked = sorted(
        entries,
        key=lambda entry: (-full_tokens.get(entry[0], entry[2]), entry[0]),
    )
    top_files = [
        {"path": path, "est_tokens": tokens} for path, _, tokens in ranked[:5]
    ]
    type_tokens: dict[str, int] = {}
    for path, _, tokens in entries:
        extension = Path(path).suffix.lower()
        type_tokens[extension] = type_tokens.get(extension, 0) + tokens
    by_type = [
        {"extension": extension, "est_tokens": tokens}
        for extension, tokens in sorted(
            type_tokens.items(), key=lambda item: (-item[1], item[0])
        )[:8]
    ]
    return {
        "est_tokens": sum(tokens for _, _, tokens in entries),
        "exact_tokens": exact_total,
        "est_ms": est_ms,
        "exact_ms": exact_ms,
        "file_count": len(entries),
        "top_files": top_files,
        "by_type": by_type,
        "warnings": list(warnings),
    }


def calc_project(
    root: Path,
    *,
    exact: bool = False,
    encoding: str = "o200k_base",
    use_gitignore: bool = True,
) -> dict[str, object]:
    """Return full/compact summaries without writing a bundle.

    ``top_files`` and ``by_type`` are lists of dictionaries. Counts cover
    content-bearing files; ``diff_pct`` is positive token savings and uses
    exact counts when requested.
    """
    _, root_resolved = _root_paths(root)
    config = _load_config(root_resolved)
    output = (root_resolved / config.output).resolve()
    # Full is raw; compact retains the focus used by `boxit compact`.
    full_entries, full_warnings, full_est_ms, full_exact, full_exact_ms = _scan_mode(
        root_resolved,
        output,
        config,
        "full",
        use_gitignore,
        exact,
        encoding,
        focus=(),
        data_mode="full",
    )
    full_tokens = {path: tokens for path, _, tokens in full_entries}
    full = _mode_summary(
        full_entries,
        full_warnings,
        full_est_ms,
        full_exact,
        full_exact_ms,
        full_tokens,
    )
    del full_entries
    compact_entries, compact_warnings, compact_est_ms, compact_exact, compact_exact_ms = _scan_mode(
        root_resolved,
        output,
        config,
        "outline",
        use_gitignore,
        exact,
        encoding,
        focus=config.focus,
        budget=config.budget,
    )
    compact = _mode_summary(
        compact_entries,
        compact_warnings,
        compact_est_ms,
        compact_exact,
        compact_exact_ms,
        full_tokens,
    )
    token_key = "exact_tokens" if exact else "est_tokens"
    baseline = full[token_key]
    diff_pct = None
    if baseline:
        diff_pct = round((baseline - compact[token_key]) / baseline * 100, 2)
    return {"full": full, "compact": compact, "diff_pct": diff_pct}


def _auto_mode(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in ALL_LANGUAGE_SUFFIXES:
        return "outline"
    if suffix in _DATA_SUFFIXES:
        return "schema+sample"
    if suffix in _EXTRACT_SUFFIXES:
        return "extracted"
    return "full" if _is_text(path, _media_type(path)) else "metadata"


def _read_source(path: Path, relative: str) -> str:
    try:
        return _read_text(path)
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"cannot read {relative}: {exc}") from exc


def _truncate_lines(content: str, max_tokens: int) -> tuple[str, bool]:
    if estimate_tokens(content) <= max_tokens:
        return content, False
    kept = ""
    for line in content.splitlines(keepends=True):
        candidate = kept + line
        if estimate_tokens(candidate) > max_tokens:
            break
        kept = candidate
    return kept, kept != content


def _apply_max_tokens(
    result: dict[str, object], content: str, max_tokens: int | None
) -> dict[str, object]:
    if max_tokens is None:
        return result
    truncated_content, truncated = _truncate_lines(content, max_tokens)
    result["content"] = truncated_content
    result["est_tokens"] = estimate_tokens(truncated_content)
    result["truncated"] = truncated
    return result


def read_project_file(
    root: Path,
    target: str | Path,
    *,
    symbol: str | None = None,
    mode: str = "auto",
    sample_size: int | None = None,
    max_tokens: int | None = None,
    list_symbols_only: bool = False,
    use_gitignore: bool = True,
) -> dict[str, object]:
    """Read one confined project file using the packager's processing rules."""
    if mode not in _READ_MODES:
        raise ValueError(f"unknown read mode: {mode}")
    if sample_size is not None and (type(sample_size) is not int or sample_size < 0):
        raise ValueError("sample_size must be a non-negative integer")
    if max_tokens is not None and (type(max_tokens) is not int or max_tokens < 0):
        raise ValueError("max_tokens must be a non-negative integer")

    path, relative, config = _resolve_read_path(root, target, use_gitignore)
    if list_symbols_only:
        text = _read_source(path, relative)
        try:
            symbols = list_symbols(Path(relative), text)
        except (ValueError, SyntaxError, RecursionError) as exc:
            raise ValueError(f"cannot list symbols in {relative}: {exc}") from exc
        return {"path": relative, "mode": "symbols", "symbols": symbols}

    if symbol is not None:
        text = _read_source(path, relative)
        try:
            detail = extract_symbol(Path(relative), text, symbol)
        except (ValueError, SyntaxError, RecursionError) as exc:
            raise ValueError(f"cannot extract symbol {symbol!r}: {exc}") from exc
        if detail is None:
            raise ValueError(f"symbol not found: {symbol}")
        content = str(detail["source"])
        result: dict[str, object] = {
            "path": relative,
            "mode": "symbol",
            "symbol": detail["name"],
            "start_line": detail["start_line"],
            "end_line": detail["end_line"],
            "est_tokens": estimate_tokens(content),
            "content": content,
        }
        return _apply_max_tokens(result, content, max_tokens)

    selected_mode = _auto_mode(path) if mode == "auto" else mode
    if selected_mode == "outline":
        data_mode, code_mode = "full", "outline"
    elif selected_mode in {"schema", "schema+sample"}:
        data_mode, code_mode = selected_mode, "full"
    else:
        data_mode, code_mode = "full", "full"
    effective_sample_size = config.sample_size if sample_size is None else sample_size
    warnings: list[str] = []
    processed = _process_file(
        path,
        relative,
        data_mode,
        effective_sample_size,
        warnings,
        code_mode,
        None,
        (),
        mode_override=(data_mode, code_mode),
    )
    if processed.action == "error":
        raise ValueError(processed.reason or f"cannot process {relative}")
    if processed.action in {"excluded", "skipped"}:
        raise ValueError(f"path is not readable: {relative}")

    if processed.content is None:
        if processed.action != "metadata":
            raise ValueError(f"no readable content for {relative}")
        result = {
            "path": relative,
            "mode": "metadata",
            "content": None,
            "est_tokens": 0,
            "media_type": processed.media_type,
            "size": processed.size,
            "sha256": processed.sha256,
        }
        if warnings:
            result["warnings"] = warnings
        return result

    content = processed.content
    effective_mode = selected_mode
    if (
        processed.action == "included"
        and processed.reason is not None
        and processed.reason.startswith("hint:")
    ):
        effective_mode = "full"
    result = {
        "path": relative,
        "mode": "metadata" if processed.action == "metadata" else effective_mode,
        "content": content,
        "est_tokens": estimate_tokens(content),
    }
    if processed.reason is not None:
        result["reason"] = processed.reason
    if warnings:
        result["warnings"] = warnings
    return _apply_max_tokens(result, content, max_tokens)
