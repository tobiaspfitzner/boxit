from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .ai import AIConfig, parse_ai_config
from .budget import parse_budget, parse_focus
from .packager import (
    CODE_MODES,
    DATA_MODES,
    DEFAULT_CODE_MODE,
    DEFAULT_OVERWRITE,
    DEFAULT_SAMPLE_SIZE,
    OVERWRITE_MODES,
)

DEFAULT_OUTPUT = "boxit.txt"
DEFAULT_DATA_MODE = "schema+sample"


@dataclass(frozen=True)
class PackConfig:
    output: str = DEFAULT_OUTPUT
    data_mode: str = DEFAULT_DATA_MODE
    sample_size: int = DEFAULT_SAMPLE_SIZE
    overwrite: str = DEFAULT_OVERWRITE
    exclude: tuple[str, ...] = ()
    code_mode: str = DEFAULT_CODE_MODE
    budget: int | None = None
    focus: tuple[str, ...] = ()
    ai: AIConfig = field(default_factory=AIConfig)


def load_config(project_root: Path) -> PackConfig:
    config_path = project_root / ".boxit" / "config.toml"
    if config_path.is_symlink():
        raise ValueError("project config must not be a symlink")
    if not config_path.exists():
        return PackConfig()
    if not config_path.is_file():
        raise ValueError(f"project config is not a file: {config_path}")

    try:
        with config_path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"cannot read project config {config_path}: {exc}") from exc

    pack = data.get("pack", {})
    if not isinstance(pack, dict):
        raise ValueError("[pack] must be a TOML table")
    unknown = set(pack) - {
        "output",
        "data_mode",
        "sample_size",
        "overwrite",
        "exclude",
        "code_mode",
        "budget",
        "focus",
    }
    if unknown:
        raise ValueError(f"unknown [pack] config keys: {', '.join(sorted(unknown))}")

    output = _output_value(project_root, pack.get("output", DEFAULT_OUTPUT))
    data_mode = pack.get("data_mode", DEFAULT_DATA_MODE)
    if not isinstance(data_mode, str) or data_mode not in DATA_MODES:
        raise ValueError(f"invalid data_mode: {data_mode}")
    sample_size = pack.get("sample_size", DEFAULT_SAMPLE_SIZE)
    if type(sample_size) is not int or sample_size < 0:
        raise ValueError("sample_size must be a non-negative integer")
    overwrite = pack.get("overwrite", DEFAULT_OVERWRITE)
    if not isinstance(overwrite, str) or overwrite not in OVERWRITE_MODES:
        raise ValueError(f"invalid overwrite mode: {overwrite}")
    exclude = _exclude_value(pack.get("exclude", []))
    code_mode = pack.get("code_mode", DEFAULT_CODE_MODE)
    if not isinstance(code_mode, str) or code_mode not in CODE_MODES:
        raise ValueError(f"invalid code_mode: {code_mode}")
    budget = parse_budget(pack.get("budget"))
    focus = parse_focus(pack.get("focus", []))
    ai_config = parse_ai_config(data.get("ai", {}))

    return PackConfig(
        output=output,
        data_mode=data_mode,
        sample_size=sample_size,
        overwrite=overwrite,
        exclude=exclude,
        code_mode=code_mode,
        budget=budget,
        focus=focus,
        ai=ai_config,
    )


def _output_value(project_root: Path, value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("output must be a non-empty relative path")
    output = Path(value)
    if output.is_absolute():
        raise ValueError("config output must be relative to the project folder")
    try:
        (project_root / output).resolve().relative_to(project_root.resolve())
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError("config output must stay inside the project folder") from exc
    return value


def _exclude_value(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError("exclude must be an array of strings")
    patterns: list[str] = []
    for pattern in value:
        if not isinstance(pattern, str) or not pattern:
            raise ValueError("exclude patterns must be non-empty strings")
        candidate = pattern[1:] if pattern.startswith("!") else pattern
        if candidate.startswith("/") or Path(candidate).is_absolute() or ".." in Path(candidate).parts:
            raise ValueError("exclude patterns must stay relative to the project folder")
        patterns.append(pattern)
    return tuple(patterns)
