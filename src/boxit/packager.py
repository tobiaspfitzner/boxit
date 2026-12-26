from __future__ import annotations

import csv
import hashlib
import json
import mimetypes
import os
import re
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree as ET

import pathspec
from pypdf import PdfReader

from .ai import AIConfig, AIError, summarize_text, triage_manifest
from .budget import (
    is_core_file,
    is_outline_capable,
    matches_focus,
    parse_budget,
    parse_focus,
)
from .formats import docx_content, parquet_content, xlsx_content
from .outline import OUTLINE_SUFFIXES, outline_content
from .symbols import render_symbols
from .tables import table_action, table_payload, table_reason

DATA_MODES = frozenset({"full", "schema", "schema+sample"})
CODE_MODES = frozenset({"full", "outline"})
DEFAULT_CODE_MODE = "full"
DEFAULT_SAMPLE_SIZE = 100
DEFAULT_OVERWRITE = "previous"
OVERWRITE_MODES = frozenset({"previous", "error"})
ARRAY_SCHEMA_ITEM_LIMIT = 100
_SKIP_DIR_NAMES = {
    ".git",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    "node_modules",
    "dist",
    "build",
    ".bundle",
    "vendor",
    "coverage",
    ".next",
    ".nuxt",
    "target",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
}
_SKIP_FILE_NAMES = {
    ".DS_Store",
    "uv.lock",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "Cargo.lock",
    "bundle.txt",
}
_SKIP_NAMES = _SKIP_DIR_NAMES | _SKIP_FILE_NAMES
_SKIP_NAMES_CASEFOLD = frozenset(name.casefold() for name in _SKIP_NAMES)
_FULL_FALLBACK_REASON = "fallback to full: processed output larger than or equal to original"

_SECRET_NAMES = {
    ".env",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "credentials.json",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "id_rsa",
    "secrets.json",
}
_SECRET_SUFFIXES = {".key", ".p12", ".pem", ".pfx"}
_TEXT_SUFFIXES = {
    ".bash",
    ".c",
    ".cc",
    ".cjs",
    ".cpp",
    ".cs",
    ".css",
    ".cts",
    ".cu",
    ".cuh",
    ".cxx",
    ".dockerfile",
    ".go",
    ".h",
    ".hh",
    ".hpp",
    ".java",
    ".jl",
    ".js",
    ".jsx",
    ".kt",
    ".lua",
    ".md",
    ".mjs",
    ".mts",
    ".php",
    ".py",
    ".r",
    ".rb",
    ".rs",
    ".rst",
    ".scala",
    ".sh",
    ".sql",
    ".swift",
    ".tf",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
    ".zsh",
}
_TEXT_MIME_TYPES = {
    "application/javascript",
    "application/json",
    "application/sql",
    "application/toml",
    "application/x-httpd-php",
    "application/x-python",
    "application/x-sh",
    "application/x-yaml",
    "application/xml",
}
_BINARY_SUFFIXES = {
    ".7z",
    ".avi",
    ".bin",
    ".bmp",
    ".bz2",
    ".dll",
    ".docx",
    ".dylib",
    ".exe",
    ".gif",
    ".gz",
    ".jpeg",
    ".jpg",
    ".mp3",
    ".mp4",
    ".otf",
    ".png",
    ".parquet",
    ".so",
    ".tar",
    ".tgz",
    ".ttf",
    ".wav",
    ".webp",
    ".woff",
    ".woff2",
    ".xlsx",
    ".xz",
    ".zip",
    ".zst",
}
_NOTEBOOK_DROP_KEYS = {"attachments", "execution_count", "outputs"}
_XML_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _is_system_root_alias(path: Path) -> bool:
    return sys.platform == "darwin" and path in {Path("/var"), Path("/tmp")}


def _absolute_root(path: Path, label: str) -> Path:
    supplied = path.absolute()
    # macOS exposes temp directories through the root-owned /var and /tmp
    # aliases; resolve() canonicalizes those without opening a user symlink.
    for component in (supplied, *supplied.parents):
        if _is_system_root_alias(component):
            continue
        if component.is_symlink():
            if component == supplied:
                raise ValueError(f"{label} is not a directory: {path}")
            raise ValueError(f"{label} must not contain a symlink: {component}")
    # Resolve the original path so symlink-aware '..' handling is identical
    # for validation and scanning.
    return path.resolve()


def _filesystem_case_insensitive(path: Path) -> bool:
    candidates = [path]
    if path.name.swapcase() == path.name:
        try:
            with os.scandir(path) as entries:
                candidates.extend(Path(entry.path) for entry in entries)
        except OSError:
            pass
    for candidate in candidates:
        variant_name = candidate.name.swapcase()
        if variant_name == candidate.name:
            continue
        try:
            if os.path.samefile(candidate, candidate.with_name(variant_name)):
                return True
        except OSError:
            pass
    return False


@dataclass
class FileResult:
    path: str
    media_type: str
    size: int | None = None
    sha256: str | None = None
    action: str = "included"
    content: str | None = None
    reason: str | None = None
    est_tokens: int = 0
    est_tokens_original: int | None = None


@dataclass
class PackStats:
    est_tokens: int = 0
    est_tokens_original: int = 0
    top_files: list[tuple[str, int]] = field(default_factory=list)


def pack_project(
    source: str | Path,
    output: str | Path,
    *,
    data_mode: str = "schema+sample",
    sample_size: int = DEFAULT_SAMPLE_SIZE,
    overwrite: str = DEFAULT_OVERWRITE,
    use_gitignore: bool = True,
    exclude: Iterable[str] = (),
    stats: PackStats | None = None,
    code_mode: str = DEFAULT_CODE_MODE,
    budget: int | str | None = None,
    focus: Iterable[str] | str | None = None,
    ai_config: AIConfig | None = None,
    ai_triage: bool = False,
    ai_summarize: bool = False,
    symbol_summarize: bool = False,
) -> list[str]:
    """Pack *source* into *output* and return human-readable warnings."""
    if data_mode not in DATA_MODES:
        raise ValueError(f"unknown data mode: {data_mode}")
    if code_mode not in CODE_MODES:
        raise ValueError(f"unknown code mode: {code_mode}")
    if sample_size < 0:
        raise ValueError("sample_size must be greater than or equal to 0")
    if overwrite not in OVERWRITE_MODES:
        raise ValueError(f"unknown overwrite mode: {overwrite}")
    if isinstance(exclude, (str, bytes)):
        raise ValueError("exclude must be an iterable of patterns")
    exclude_patterns = tuple(exclude)
    budget = parse_budget(budget)
    focus = parse_focus(focus)
    if ai_config is None:
        ai_config = AIConfig()
    ai_warning = None
    if ai_triage and not focus and budget is None:
        ai_triage = False
        ai_warning = "--ai requires --focus and/or --budget; skipping AI triage"

    source_path = Path(source).expanduser()
    output_path = Path(output).expanduser()
    if not source_path.is_dir():
        raise ValueError(f"source is not a directory: {source_path}")
    source_path = _absolute_root(source_path, "source").resolve()
    if output_path.is_symlink():
        raise ValueError("output must not be a symlink")
    output_path = output_path.resolve()
    if not isinstance(ai_config.cache_dir, str):
        raise ValueError("AI cache_dir must be a project subdirectory")
    cache_value = ai_config.cache_dir.strip()
    cache_path = Path(cache_value)
    if (
        not cache_value
        or cache_path.is_absolute()
        or ".." in cache_path.parts
        or cache_path == Path(".")
    ):
        raise ValueError("AI cache_dir must be a project subdirectory")
    cache_dir = source_path / cache_path
    _ensure_output_allowed(output_path, source_path, cache_dir)
    if output_path.exists() and output_path.is_dir():
        raise ValueError(f"output is a directory: {output_path}")
    if output_path.exists() and not output_path.is_file():
        raise ValueError(f"output is not a regular file: {output_path}")
    if output_path.exists() and not _can_replace_output(output_path, overwrite):
        raise ValueError("output exists and is not a replaceable previous boxit export")

    # shortcut: XML tree and full JSON parsing use memory proportional to input, stream them for very large projects.
    results, warnings = _collect_files(
        source_path,
        output_path,
        data_mode,
        sample_size,
        use_gitignore,
        exclude_patterns,
        code_mode,
        budget,
        focus,
        cache_dir,
    )
    results.sort(key=lambda result: result.path)
    if ai_warning:
        warnings.append(ai_warning)
    if symbol_summarize:
        results, warnings = _apply_symbol_summaries(
            results, warnings, ai_config, cache_dir, focus, source_path
        )
    if ai_summarize:
        results, warnings = _apply_ai_summaries(
            results, warnings, ai_config, cache_dir, sample_size, budget, focus, source_path
        )
    if ai_triage and (focus or budget is not None):
        try:
            actions = triage_manifest(
                ai_config, _compact_manifest(results), focus, cache_dir, source_root=source_path
            )
            results = _apply_triage(
                results, actions, ai_config, cache_dir, sample_size, budget, focus, source_path
            )
        except AIError as exc:
            warnings.append(f"AI triage failed: {exc}; using deterministic budget heuristic")
            if budget is not None:
                results, warnings = _apply_budget(results, warnings, budget, focus)
    elif budget is not None:
        results, warnings = _apply_budget(results, warnings, budget, focus)
    _write_xml(_build_xml(results), output_path)
    if stats is not None:
        stats.est_tokens = sum(result.est_tokens for result in results)
        stats.est_tokens_original = sum(
            result.est_tokens_original or 0 for result in results
        )
        stats.top_files = [
            (result.path, result.est_tokens)
            for result in sorted(
                (result for result in results if result.content is not None),
                key=lambda result: (-result.est_tokens, result.path),
            )[:5]
        ]
    return warnings


def _append_hint_warning(warnings: list[str], reason: str | None) -> None:
    """Append a missing-grammar hint to *warnings* at most once per run."""
    if reason is not None and reason.startswith("hint: ") and reason not in warnings:
        warnings.append(reason)


def _apply_budget(
    results: list[FileResult],
    warnings: list[str],
    budget: int,
    focus: tuple[str, ...],
) -> tuple[list[FileResult], list[str]]:
    def protected(result: FileResult) -> bool:
        return is_core_file(result.path) or matches_focus(result.path, focus)

    def total_tokens() -> int:
        return sum(result.est_tokens for result in results if result.content is not None)

    def can_outline(result: FileResult) -> bool:
        return (
            result.content is not None
            and result.est_tokens > 0
            and result.action == "included"
            and is_outline_capable(result.path)
            and not protected(result)
        )

    def downgrade_outline(result: FileResult) -> bool:
        outline = outline_content(Path(result.path), result.content)
        if outline is None:
            return False
        action, content, reason = outline
        _append_hint_warning(warnings, reason)
        if action != "outline" or len(content) >= len(result.content):
            return False
        result.content = content
        result.action = "outline"
        result.reason = reason or "budget outline"
        result.est_tokens = _tokens(len(content))
        return True

    def to_metadata(result: FileResult) -> None:
        result.content = None
        result.action = "metadata"
        result.reason = "budget limit"
        result.est_tokens = 0

    current_total = total_tokens()
    if current_total <= budget:
        return results, warnings

    test_directories = {"test", "tests", "examples", "fixtures"}

    def is_test_example(result: FileResult) -> bool:
        return any(part in test_directories for part in Path(result.path).parts)

    stage1 = sorted(
        (
            result
            for result in results
            if is_test_example(result) and can_outline(result)
        ),
        key=lambda result: (-result.est_tokens, result.path),
    )
    for result in stage1:
        old_tokens = result.est_tokens
        if downgrade_outline(result):
            current_total += result.est_tokens - old_tokens
        else:
            to_metadata(result)
            current_total -= old_tokens
        if current_total <= budget:
            return results, warnings

    stage2 = sorted(
        (result for result in results if can_outline(result)),
        key=lambda result: (-result.est_tokens, result.path),
    )
    for result in stage2:
        old_tokens = result.est_tokens
        if downgrade_outline(result):
            current_total += result.est_tokens - old_tokens
            if current_total <= budget:
                return results, warnings

    current_total = total_tokens()
    stage3 = sorted(
        (
            result
            for result in results
            if result.content is not None
            and result.est_tokens > 0
            and not protected(result)
        ),
        key=lambda result: (-result.est_tokens, result.path),
    )
    for result in stage3:
        old_tokens = result.est_tokens
        to_metadata(result)
        current_total -= old_tokens
        if current_total <= budget:
            return results, warnings

    warnings.append(
        f"budget limit could not be reached: ~{current_total} processed tokens "
        f"remain above {budget}"
    )
    return results, warnings


def _compact_manifest(results: list[FileResult]) -> list[dict]:
    return [
        {
            "path": result.path,
            "est_tokens": result.est_tokens,
            "est_tokens_original": result.est_tokens_original,
        }
        for result in results
        if result.content is not None and not _is_secret(Path(result.path))
    ]


def _reprocess_result(
    result: FileResult,
    data_mode: str,
    code_mode: str,
    sample_size: int,
    budget: int | None,
    focus: tuple[str, ...],
    source_path: Path,
) -> FileResult | None:
    processed = _process_file(
        source_path / result.path,
        result.path,
        data_mode,
        sample_size,
        [],
        code_mode,
        budget,
        focus,
        mode_override=(data_mode, code_mode),
        record_warnings=False,
    )
    if processed.action == "error":
        return None
    processed.size = result.size
    processed.sha256 = result.sha256
    processed.est_tokens_original = result.est_tokens_original
    return processed


def _reprocess_outline(
    result: FileResult,
    sample_size: int,
    budget: int | None,
    focus: tuple[str, ...],
    source_path: Path,
) -> FileResult | None:
    processed = _reprocess_result(result, "full", "outline", sample_size, budget, focus, source_path)
    if processed is None or processed.action != "outline" or processed.content is None:
        return None
    original_tokens = result.est_tokens_original
    if original_tokens is not None and processed.est_tokens >= original_tokens:
        return None
    if original_tokens is None and len(processed.content) >= len(result.content or ""):
        return None
    return processed


def _apply_symbol_summaries(
    results: list[FileResult],
    warnings: list[str],
    config: AIConfig,
    cache_dir: Path,
    focus: tuple[str, ...],
    source_path: Path,
) -> tuple[list[FileResult], list[str]]:
    for index, result in enumerate(results):
        if (
            result.content is None
            or _is_secret(Path(result.path))
            or is_core_file(result.path)
            or matches_focus(result.path, focus)
            or Path(result.path).suffix.lower() not in OUTLINE_SUFFIXES
        ):
            continue
        path = source_path / result.path
        try:
            text = _read_text(path)
        except OSError as exc:
            warnings.append(f"symbol summarization failed for {result.path}: {exc}")
            continue
        rendered, action, reason, symbol_warnings = render_symbols(
            path, text, config, focus, cache_dir, source_path
        )
        for warning in symbol_warnings:
            if warning.startswith("hint: "):
                _append_hint_warning(warnings, warning)
            else:
                warnings.append(warning)
        if not focus and action == "outline" and len(rendered) * 2 > len(text):
            fallback = outline_content(path, text)
            if fallback is not None:
                _append_hint_warning(warnings, fallback[2])
            if (
                fallback is not None
                and fallback[0] == "outline"
                and len(fallback[1]) < len(text)
                and len(fallback[1]) < len(rendered)
            ):
                rendered = fallback[1]
                reason = "symbol outline fallback"
        if action is None:
            continue
        results[index] = replace(
            result,
            content=rendered,
            action=action,
            reason=reason,
            est_tokens=_tokens(len(rendered)),
            est_tokens_original=result.est_tokens_original,
        )
    return results, warnings


def _apply_ai_summaries(
    results: list[FileResult],
    warnings: list[str],
    config: AIConfig,
    cache_dir: Path,
    sample_size: int,
    budget: int | None,
    focus: tuple[str, ...],
    source_path: Path,
) -> tuple[list[FileResult], list[str]]:
    for index, result in enumerate(results):
        if result.content is None or _is_secret(Path(result.path)):
            continue
        original_tokens = result.est_tokens_original
        if original_tokens is None or original_tokens <= config.summarize_over_tokens:
            continue
        try:
            full = _reprocess_result(result, "full", "full", sample_size, budget, focus, source_path)
            if full is None or full.content is None:
                raise AIError("full content unavailable")
            summary = summarize_text(config, result.path, full.content, cache_dir, source_root=source_path)
            if not summary.strip() or len(summary) >= len(full.content):
                raise AIError("summary is not shorter")
            results[index] = replace(
                full,
                content=summary,
                action="summarized",
                reason="ai summary",
                est_tokens=_tokens(len(summary)),
                est_tokens_original=result.est_tokens_original,
            )
        except AIError as exc:
            warnings.append(f"AI summary failed for {result.path}: {exc}")
    return results, warnings


def _apply_triage(
    results: list[FileResult],
    actions: dict[str, str],
    config: AIConfig,
    cache_dir: Path,
    sample_size: int,
    budget: int | None,
    focus: tuple[str, ...],
    source_path: Path,
) -> list[FileResult]:
    candidates = [
        result
        for result in results
        if result.content is not None and not _is_secret(Path(result.path))
    ]
    candidate_paths = {result.path for result in candidates}
    if set(actions) != candidate_paths:
        raise AIError("triage paths do not match candidates")

    updated: list[FileResult] = []
    for result in results:
        if result.path not in candidate_paths:
            updated.append(result)
            continue
        action = actions[result.path]
        if action == "metadata":
            updated.append(
                replace(result, content=None, action="metadata", reason="ai triage", est_tokens=0)
            )
            continue
        if action == "full":
            processed = _reprocess_result(result, "full", "full", sample_size, budget, focus, source_path)
            if processed is None:
                raise AIError("full reprocess failed")
            updated.append(processed)
            continue
        if action == "outline":
            processed = _reprocess_outline(result, sample_size, budget, focus, source_path)
            if processed is None:
                raise AIError("outline unavailable")
            updated.append(processed)
            continue
        if action == "summary":
            full = _reprocess_result(result, "full", "full", sample_size, budget, focus, source_path)
            if full is None or full.content is None:
                raise AIError("full content unavailable")
            summary = summarize_text(config, result.path, full.content, cache_dir, source_root=source_path)
            if not summary.strip() or len(summary) >= len(full.content):
                raise AIError("summary is not shorter")
            updated.append(
                replace(
                    full,
                    content=summary,
                    action="summarized",
                    reason="ai summary",
                    est_tokens=_tokens(len(summary)),
                    est_tokens_original=result.est_tokens_original,
                )
            )
            continue
        raise AIError("invalid triage action")
    return updated


def _collect_files(
    source: Path,
    output: Path,
    data_mode: str,
    sample_size: int,
    use_gitignore: bool,
    exclude: tuple[str, ...],
    code_mode: str,
    budget: int | None,
    focus: tuple[str, ...],
    cache_dir: Path | None = None,
    case_insensitive: bool | None = None,
) -> tuple[list[FileResult], list[str]]:
    results: list[FileResult] = []
    warnings: list[str] = []
    if case_insensitive is None:
        case_insensitive = _filesystem_case_insensitive(source)
    exclude_spec, negations = _exclude_spec(
        source, use_gitignore, exclude, case_insensitive=case_insensitive
    )
    cache_relative = (
        cache_dir.relative_to(source).as_posix()
        if cache_dir is not None
        else ".boxit/cache"
    )
    cache_key = cache_relative.casefold() if case_insensitive else cache_relative
    output_resolved = output.resolve()
    output_key = (
        os.fspath(output_resolved).casefold()
        if case_insensitive
        else os.fspath(output_resolved)
    )
    for directory, dirnames, filenames in os.walk(
        source, topdown=True, followlinks=False, onerror=_raise_os_error
    ):
        current = Path(directory)
        kept_dirs = []
        for name in sorted(dirnames):
            path = current / name
            relative = path.relative_to(source).as_posix()
            relative_key = relative.casefold() if case_insensitive else relative
            if relative_key == cache_key or relative_key.startswith(cache_key + "/"):
                pass
            elif path.is_symlink():
                relative = path.relative_to(source).as_posix()
                warnings.append(f"{relative}/: skipped symlink directory")
                results.append(
                    FileResult(
                        f"{relative}/",
                        "application/octet-stream",
                        action="skipped",
                        reason="symlink directory not followed",
                    )
                )
            elif _is_hard_excluded_name(name, case_insensitive=case_insensitive):
                relative = path.relative_to(source).as_posix()
                warnings.append(f"{relative}/: skipped generated/VCS directory")
                results.append(
                    FileResult(
                        f"{relative}/",
                        "application/octet-stream",
                        action="skipped",
                        reason="directory excluded",
                    )
                )
            elif (
                exclude_spec is not None
                and exclude_spec.match_file(f"{relative_key}/")
                and not _negation_can_reinclude(negations, relative_key)
            ):
                warnings.append(f"{relative}/: skipped by exclude rules")
                results.append(
                    FileResult(
                        f"{relative}/",
                        "application/octet-stream",
                        action="skipped",
                        reason="exclude rule",
                    )
                )
            else:
                kept_dirs.append(name)
        dirnames[:] = kept_dirs

        for name in sorted(filenames):
            path = current / name
            relative = path.relative_to(source).as_posix()
            relative_key = relative.casefold() if case_insensitive else relative
            if relative_key == cache_key or relative_key.startswith(cache_key + "/"):
                continue
            if path.is_symlink():
                warnings.append(f"{relative}: skipped symlink")
                results.append(
                    FileResult(
                        relative,
                        "application/octet-stream",
                        action="skipped",
                        reason="symlink not followed",
                    )
                )
                continue
            if _is_hard_excluded_name(name, case_insensitive=case_insensitive):
                warnings.append(f"{relative}: skipped generated file")
                results.append(
                    FileResult(
                        relative,
                        _media_type(path),
                        action="skipped",
                        reason="generated file excluded",
                    )
                )
                continue
            resolved_path = path.resolve()
            if resolved_path == output_resolved or (
                case_insensitive
                and os.fspath(resolved_path).casefold() == output_key
            ):
                continue
            if not path.is_file():
                continue
            if (
                exclude_spec is not None
                and exclude_spec.match_file(relative_key)
                and not _is_secret(path)
            ):
                warnings.append(f"{relative}: skipped by exclude rules")
                results.append(
                    FileResult(
                        relative,
                        _media_type(path),
                        action="skipped",
                        reason="exclude rule",
                    )
                )
                continue
            if _is_previous_boxit(path):
                warnings.append(f"{relative}: skipped previous boxit bundle")
                results.append(
                    FileResult(
                        relative,
                        _media_type(path),
                        action="skipped",
                        reason="previous boxit bundle excluded",
                    )
                )
                continue
            results.append(
                _process_file(
                    path,
                    relative,
                    data_mode,
                    sample_size,
                    warnings,
                    code_mode,
                    budget,
                    focus,
                )
            )
    return results, warnings


def _raise_os_error(error: OSError) -> None:
    raise error


def _exclude_spec(
    source: Path,
    use_gitignore: bool,
    exclude: tuple[str, ...],
    *,
    case_insensitive: bool | None = None,
) -> tuple[pathspec.PathSpec | None, tuple[pathspec.Pattern, ...]]:
    lines: list[str] = []
    if use_gitignore:
        gitignore = source / ".gitignore"
        if gitignore.is_symlink():
            raise ValueError(".gitignore must not be a symlink")
        if gitignore.exists():
            if not gitignore.is_file():
                raise ValueError(".gitignore is not a file")
            lines.extend(_read_text(gitignore, "utf-8-sig").splitlines())
    lines.extend(exclude)
    if case_insensitive is None:
        case_insensitive = _filesystem_case_insensitive(source)
    if case_insensitive:
        lines = [line.casefold() for line in lines]
    if not lines:
        return None, ()
    spec = pathspec.PathSpec.from_lines("gitignore", lines)
    negations = tuple(pattern for pattern in spec.patterns if pattern.include is False)
    return spec, negations


@lru_cache(maxsize=128)
def _negation_parts(
    raw: str,
) -> tuple[tuple[str, ...], tuple[pathspec.Pattern | None, ...]]:
    if raw.startswith("!"):
        raw = raw[1:]
    if not raw.endswith("\\ "):
        raw = raw.rstrip()
    rooted = raw.startswith("/")
    if rooted:
        raw = raw[1:]
    if raw in {"", "/"}:
        return ("**",), (None,)
    parts = raw.split("/")
    if not rooted and (
        len(parts) == 1 or (len(parts) == 2 and not parts[1])
    ):
        if parts[0] != "**":
            parts.insert(0, "**")
    if parts and not parts[-1]:
        parts[-1] = "**"
    compacted: list[str] = []
    for part in parts:
        if part == "**" and compacted and compacted[-1] == "**":
            continue
        compacted.append(part)
    if not compacted or any(not part for part in compacted):
        return ("**",), (None,)
    try:
        matchers = tuple(
            None
            if part == "**"
            else pathspec.PathSpec.from_lines("gitignore", [f"/{part}"]).patterns[0]
            for part in compacted
        )
    except ValueError:
        return ("**",), (None,)
    return tuple(compacted), matchers


def _negation_can_reinclude(
    patterns: tuple[pathspec.Pattern, ...], directory: str
) -> bool:
    directory_parts = directory.split("/")
    for pattern in patterns:
        raw = pattern.pattern
        if not isinstance(raw, str):
            return True
        parts, matchers = _negation_parts(raw)

        @lru_cache(maxsize=None)
        def matches(pattern_index: int, directory_index: int) -> bool:
            if pattern_index == len(parts):
                # A final '*' matches only its segment, not its descendants.
                return parts[-1] != "*"
            if directory_index == len(directory_parts):
                return True
            part = parts[pattern_index]
            if part == "**":
                return any(
                    matches(pattern_index + 1, directory_index + offset)
                    for offset in range(len(directory_parts) - directory_index + 1)
                )
            matcher = matchers[pattern_index]
            return (
                matcher is not None
                and matcher.match_file(directory_parts[directory_index]) is not None
                and matches(pattern_index + 1, directory_index + 1)
            )

        if matches(0, 0):
            return True
    return False


def _process_file(
    path: Path,
    relative: str,
    data_mode: str,
    sample_size: int,
    warnings: list[str],
    code_mode: str,
    budget: int | None,
    focus: tuple[str, ...],
    mode_override: tuple[str, str] | None = None,
    record_warnings: bool = True,
) -> FileResult:
    if mode_override is not None:
        data_mode, code_mode = mode_override
    if not record_warnings:
        warnings = []
    media_type = _media_type(path)
    if _is_secret(path):
        warnings.append(f"{relative}: excluded secret-like file")
        return FileResult(
            relative,
            media_type,
            action="excluded",
            reason="secret-like filename",
        )

    try:
        size, sha256 = _metadata(path)
    except OSError as exc:
        message = f"{relative}: cannot read metadata ({exc})"
        warnings.append(message)
        return FileResult(relative, media_type, action="error", reason=message)

    try:
        suffix = path.suffix.lower()
        if mode_override is None:
            focused = matches_focus(relative, focus)
            core = is_core_file(relative)
            if (budget is not None or focus) and (focused or core):
                if suffix in {".json", ".csv", ".xlsx", ".parquet"}:
                    data_mode = "full"
                code_mode = "full"
            elif budget is None and focus and is_outline_capable(relative):
                code_mode = "outline"
        original_chars: int | None = None
        if suffix == ".pdf":
            action, content, reason = "included", _pdf_text(path), None
        elif suffix == ".ipynb":
            content, original_chars = _notebook_text(path)
            action, reason = "included", None
        elif suffix == ".json":
            action, content, reason, original_chars = _json_content(
                path, relative, data_mode, sample_size, warnings
            )
        elif suffix == ".csv":
            action, content, reason, original_chars = _csv_content(
                path, data_mode, sample_size
            )
        elif suffix == ".xlsx":
            action, content, reason, original_chars = xlsx_content(
                path, data_mode, sample_size
            )
        elif suffix == ".parquet":
            action, content, reason, original_chars = parquet_content(
                path, data_mode, sample_size
            )
        elif suffix == ".docx":
            action, content, reason, original_chars = docx_content(path)
        elif _is_text(path, media_type):
            content = _read_text(path)
            original_chars = len(content)
            if code_mode == "outline":
                outline = outline_content(path, content)
                if outline is not None:
                    action, content, reason = outline
                    _append_hint_warning(warnings, reason)
                else:
                    action, reason = "included", None
            else:
                action, reason = "included", None
        else:
            return FileResult(
                relative,
                media_type,
                size,
                sha256,
                action="metadata",
                reason="binary content omitted",
                est_tokens=0,
                est_tokens_original=_tokens(size),
            )
    except (OSError, UnicodeError, ValueError, csv.Error) as exc:
        message = f"{relative}: {exc}"
        warnings.append(message)
        return FileResult(
            relative,
            media_type,
            size,
            sha256,
            action="error",
            reason=message,
            est_tokens=0,
            est_tokens_original=_tokens(size),
        )

    return FileResult(
        relative,
        media_type,
        size,
        sha256,
        action=action,
        content=content,
        reason=reason,
        est_tokens=_tokens(len(content)) if content is not None else 0,
        est_tokens_original=(
            _tokens(original_chars)
            if original_chars is not None
            else _tokens(size)
        ),
    )


def _media_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".ts", ".tsx", ".mts", ".cts"}:
        return "text/typescript"
    if suffix == ".ipynb":
        return "application/x-ipynb+json"
    if suffix == ".json":
        return "application/json"
    if suffix == ".csv":
        return "text/csv"
    if suffix == ".pdf":
        return "application/pdf"
    if suffix == ".xlsx":
        return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if suffix == ".docx":
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if suffix == ".parquet":
        return "application/vnd.apache.parquet"
    guessed, encoding = mimetypes.guess_type(path.name)
    if encoding == "gzip":
        return "application/gzip"
    if encoding:
        return "application/octet-stream"
    if guessed:
        return guessed
    if suffix in _TEXT_SUFFIXES:
        return "text/plain"
    return "application/octet-stream"


def _is_secret(path: Path) -> bool:
    # shortcut: filename-based secret detection, add content rules for unknown secrets.
    name = path.name.lower()
    return (
        name in _SECRET_NAMES
        or name.startswith(".env.")
        or path.suffix.lower() in _SECRET_SUFFIXES
    )


def _read_text(path: Path, encoding: str = "utf-8") -> str:
    with path.open("r", encoding=encoding, newline="") as handle:
        return handle.read()


def _tokens(chars: int) -> int:
    return (chars + 3) // 4


def _is_hard_excluded_name(name: str, *, case_insensitive: bool = False) -> bool:
    if case_insensitive:
        return name.casefold() in _SKIP_NAMES_CASEFOLD or name.lower().endswith(
            (".min.js", ".min.css", ".map")
        )
    return name in _SKIP_NAMES or name.lower().endswith((".min.js", ".min.css", ".map"))


def _ensure_output_allowed(
    output_path: Path, source_path: Path, cache_dir: Path | None = None
) -> None:
    case_insensitive = _filesystem_case_insensitive(source_path)
    if output_path.name == "bundle.txt" or (
        case_insensitive and output_path.name.casefold() == "bundle.txt"
    ):
        raise ValueError("legacy bundle.txt must not be used as output")

    def relative_to_source(path: Path) -> Path | None:
        try:
            return path.relative_to(source_path)
        except ValueError:
            if not case_insensitive:
                return None
            source_key = os.fspath(source_path).casefold()
            path_key = os.fspath(path).casefold()
            try:
                relative = Path(os.path.relpath(path_key, source_key))
            except ValueError:
                return None
            if relative.is_absolute() or (
                relative.parts and relative.parts[0] == os.pardir
            ):
                return None
            return relative

    relative = relative_to_source(output_path)
    if relative is not None:
        relative_posix = relative.as_posix()
        cache_relative = (
            relative_to_source(cache_dir)
            if cache_dir is not None
            else Path(".boxit/cache")
        )
        relative_key = relative_posix.casefold() if case_insensitive else relative_posix
        if cache_relative is not None:
            cache_key = cache_relative.as_posix()
            if case_insensitive:
                cache_key = cache_key.casefold()
            if relative_key == cache_key or relative_key.startswith(cache_key + "/"):
                raise ValueError("output must not be in the AI cache directory")
        if any(
            _is_hard_excluded_name(part, case_insensitive=case_insensitive)
            for part in relative.parts
        ):
            raise ValueError("output must not be in a hard-excluded path")
        config_key = ".boxit/config.toml"
        if case_insensitive:
            config_key = config_key.casefold()
        if relative_key == config_key:
            raise ValueError("output must not overwrite the project config")
    if output_path == source_path / ".boxit" / "config.toml":
        raise ValueError("output must not overwrite the project config")


def _can_replace_output(path: Path, overwrite: str) -> bool:
    return overwrite == "previous" and _is_previous_boxit(path)


def _is_previous_boxit(path: Path) -> bool:
    if _is_secret(path):
        return False
    try:
        with path.open("rb") as handle:
            prefix = handle.read(65536).lstrip()
    except OSError:
        return False
    if prefix.startswith(b"\xef\xbb\xbf"):
        prefix = prefix[3:].lstrip()
    if not (prefix.startswith(b"<?xml") or prefix.startswith(b"<boxit")):
        return False
    parser = ET.XMLPullParser(events=("start", "end"))
    depth = 0
    root_seen = False
    manifest_seen = False
    files_seen = False

    def consume(events) -> bool:
        nonlocal depth, root_seen, manifest_seen, files_seen
        for event, element in events:
            if event == "start":
                depth += 1
                if depth == 1:
                    if element.tag != "boxit" or element.attrib.get("version") != "2":
                        return False
                    root_seen = True
                elif depth == 2:
                    if element.tag == "manifest":
                        manifest_seen = True
                    elif element.tag == "files":
                        files_seen = True
            else:
                depth -= 1
                if depth < 0:
                    return False
        return True

    try:
        with path.open("rb") as handle:
            while chunk := handle.read(65536):
                parser.feed(chunk)
                if not consume(parser.read_events()):
                    return False
        parser.close()
        if not consume(parser.read_events()):
            return False
    except (OSError, ET.ParseError, ValueError, LookupError):
        return False
    return root_seen and manifest_seen and files_seen and depth == 0


def _metadata(path: Path) -> tuple[int, str]:
    size = path.stat().st_size
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return size, digest.hexdigest()


def _is_text(path: Path, media_type: str) -> bool:
    suffix = path.suffix.lower()
    if suffix in _BINARY_SUFFIXES:
        return False
    if (
        suffix in _TEXT_SUFFIXES
        or media_type.startswith("text/")
        or media_type in _TEXT_MIME_TYPES
    ):
        return True
    if media_type.startswith(("image/", "audio/", "video/", "font/")):
        return False
    try:
        with path.open("rb") as handle:
            chunk = handle.read(8192)
        if b"\0" in chunk:
            return False
        chunk.decode("utf-8")
        return True
    except (OSError, UnicodeDecodeError):
        return False


def _json_content(
    path: Path,
    relative: str,
    data_mode: str,
    sample_size: int,
    warnings: list[str],
) -> tuple[str, str, str | None, int]:
    original_text = _read_text(path)
    if data_mode == "full":
        return "included", original_text, None, len(original_text)
    text = original_text.removeprefix("\ufeff")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        warnings.append(f"{relative}: invalid JSON; included as text")
        return "included", original_text, "invalid JSON; included as text", len(original_text)

    schema = _infer_json_schema(data)
    if data_mode == "schema":
        payload = {"schema": schema}
        action = "schema"
        reason = "JSON schema"
    else:
        sample, sampled_count, total_count = _sample_json(data, sample_size)
        payload = {
            "schema": schema,
            "sample": sample,
            "sampled_items": sampled_count,
            "total_items": total_count,
        }
        action = "sampled"
        reason = f"JSON schema+sample (sample_size={sample_size})"
    processed = json.dumps(payload, ensure_ascii=False, indent=2)
    if len(processed) >= len(original_text):
        return "included", original_text, _FULL_FALLBACK_REASON, len(original_text)
    return action, processed, reason, len(original_text)


def _infer_json_schema(value: object) -> dict[str, object]:
    if isinstance(value, dict):
        return {
            "type": "object",
            "properties": {
                key: _infer_json_schema(item) for key, item in value.items()
            },
        }
    if isinstance(value, list):
        inspected = value[:ARRAY_SCHEMA_ITEM_LIMIT]
        schema: dict[str, object] = {
            "type": "array",
            "length": len(value),
            "item_types": sorted({_json_type(item) for item in inspected}),
        }
        if inspected:
            schema["items"] = _array_item_schema(inspected)
        if len(value) > len(inspected):
            schema["schema_truncated"] = True
            schema["items_inspected"] = len(inspected)
        return schema
    return {"type": _json_type(value)}


def _array_item_schema(values: list[object]) -> dict[str, object]:
    values = values[:ARRAY_SCHEMA_ITEM_LIMIT]
    unique: list[dict[str, object]] = []
    seen: set[str] = set()
    for value in values:
        schema = _infer_json_schema(value)
        marker = json.dumps(schema, sort_keys=True, ensure_ascii=True)
        if marker not in seen:
            seen.add(marker)
            unique.append(schema)
    if len(unique) == 1:
        return unique[0]
    return {"one_of": unique}


def _json_type(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "unknown"


def _sample_json(value: object, sample_size: int) -> tuple[object, int, int]:
    if isinstance(value, list):
        sample = value[:sample_size]
        return sample, len(sample), len(value)
    if isinstance(value, dict):
        keys = list(value)[:sample_size]
        return {key: value[key] for key in keys}, len(keys), len(value)
    if sample_size:
        return value, 1, 1
    return None, 0, 1


def _csv_content(
    path: Path, data_mode: str, sample_size: int
) -> tuple[str, str, str | None, int]:
    if data_mode == "full":
        text = _read_text(path)
        return "included", text, None, len(text)

    csv.field_size_limit(sys.maxsize)
    original_chars = 0
    with path.open("r", encoding="utf-8-sig", newline="") as handle:

        def lines():
            nonlocal original_chars
            for line in handle:
                original_chars += len(line)
                yield line

        reader = csv.reader(lines())
        header = [
            name or f"column_{index + 1}"
            for index, name in enumerate(next(reader, []))
        ]
        payload = table_payload(header, reader, data_mode, sample_size)
    processed = json.dumps(payload, ensure_ascii=False)
    if len(processed) >= original_chars:
        original_text = _read_text(path)
        return "included", original_text, _FULL_FALLBACK_REASON, len(original_text)
    return (
        table_action(data_mode),
        processed,
        table_reason("CSV", data_mode, sample_size),
        original_chars,
    )


def _notebook_text(path: Path) -> tuple[str, int]:
    text = _read_text(path, "utf-8-sig")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("notebook root must be a JSON object")
    cells = data.get("cells")
    if isinstance(cells, list):
        for cell in cells:
            if isinstance(cell, dict):
                for key in _NOTEBOOK_DROP_KEYS:
                    cell.pop(key, None)
    return json.dumps(data, ensure_ascii=False, indent=2), len(text)


def _pdf_text(path: Path) -> str:
    try:
        reader = PdfReader(str(path))
        text = "\n\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception as exc:
        raise ValueError(
            f"PDF text extraction failed ({type(exc).__name__})"
        ) from exc
    if not text.strip():
        raise ValueError("PDF contains no extractable text")
    return text


def _xml_safe(value: str) -> str:
    return _XML_INVALID.sub("\ufffd", value)


def _build_xml(results: list[FileResult]) -> ET.Element:
    root = ET.Element("boxit", {"version": "2"})
    manifest = ET.SubElement(root, "manifest")
    files = ET.SubElement(root, "files")
    for result in results:
        attributes = {
            "path": _xml_safe(result.path),
            "action": result.action,
        }
        for key, value in (
            ("media_type", result.media_type),
            ("size", result.size),
            ("sha256", result.sha256),
            ("reason", result.reason),
            ("est_tokens", result.est_tokens),
            ("est_tokens_original", result.est_tokens_original),
        ):
            if value is not None:
                attributes[key] = _xml_safe(str(value))
        ET.SubElement(manifest, "entry", attributes)

        file_element = ET.SubElement(
            files,
            "file",
            {"path": attributes["path"], "action": result.action},
        )
        if result.content is not None:
            content = ET.SubElement(file_element, "content")
            content.text = _xml_safe(result.content)
        elif result.action == "metadata":
            metadata_attributes = {
                key: attributes[key]
                for key in ("media_type", "size", "sha256")
                if key in attributes
            }
            ET.SubElement(file_element, "metadata", metadata_attributes)
        else:
            placeholder = ET.SubElement(file_element, "placeholder")
            placeholder.text = _xml_safe(result.reason or result.action)
    if len(manifest):
        manifest.text = "\n  "
        for index, entry in enumerate(manifest):
            entry.tail = "\n" if index == len(manifest) - 1 else "\n  "
    return root


def _write_xml(root: ET.Element, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=output.parent,
            prefix=f".{output.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            payload = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            handle.write(
                payload.replace(b"\r", b"&#13;")
                .replace(b"\xe2\x80\xa8", b"&#x2028;")
                .replace(b"\xe2\x80\xa9", b"&#x2029;")
            )
        os.replace(temporary, output)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
