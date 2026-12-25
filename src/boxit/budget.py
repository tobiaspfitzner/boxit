from __future__ import annotations

import re
from pathlib import Path

from .outline import OUTLINE_SUFFIXES

CORE_FILES = frozenset(
    {"README.md", "SPEC.md", "AGENTS.md", "llms.txt", "pyproject.toml", "package.json"}
)


def parse_budget(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("budget must be a non-negative integer or k-suffixed string")
    if isinstance(value, int):
        if value < 0:
            raise ValueError("budget must be non-negative")
        return value
    if isinstance(value, str):
        match = re.fullmatch(r"(\d+)([kK]?)", value.strip())
        if match is None:
            raise ValueError(f"invalid budget: {value}")
        number = int(match.group(1))
        if match.group(2):
            number *= 1000
        return number
    raise ValueError("budget must be a non-negative integer or k-suffixed string")


def parse_focus(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        parts = value.split(",")
    else:
        try:
            parts = list(value)
        except TypeError as exc:
            raise ValueError("focus must be a comma-separated string or an iterable of strings") from exc
        if not all(isinstance(part, str) for part in parts):
            raise ValueError("focus entries must be strings")

    normalized: list[str] = []
    for part in parts:
        normalized_part = part.strip().casefold()
        if normalized_part and normalized_part not in normalized:
            normalized.append(normalized_part)
    return tuple(normalized)


def matches_focus(path: str, focus: tuple[str, ...]) -> bool:
    folded = path.casefold()
    return any(term.casefold() in folded for term in focus)


def is_core_file(path: str) -> bool:
    return path.removeprefix("./") in CORE_FILES


def is_outline_capable(path: str) -> bool:
    return Path(path).suffix.lower() in OUTLINE_SUFFIXES
