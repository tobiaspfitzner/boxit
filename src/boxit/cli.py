from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from . import __version__
from .budget import parse_budget, parse_focus
from .config import load_config
from .packager import CODE_MODES, DATA_MODES, PackStats, pack_project


def _non_negative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if number < 0:
        raise argparse.ArgumentTypeError("must be greater than or equal to 0")
    return number


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="boxit",
        description="Pack the current project or a selected folder into AI-readable XML text.",
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="show version and exit",
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=["pack"],
        help="optional pack subcommand",
    )
    parser.add_argument(
        "quelle",
        type=Path,
        nargs="?",
        help="source project folder (default: current folder)",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="output .txt file (default: project config or boxit.txt)",
    )
    parser.add_argument(
        "--data-mode",
        choices=sorted(DATA_MODES),
        default=None,
        help="JSON/CSV handling (default: project config)",
    )
    parser.add_argument(
        "--sample-size",
        type=_non_negative_int,
        default=None,
        help="maximum JSON/CSV sample items (default: project config)",
    )
    parser.add_argument(
        "--no-gitignore",
        action="store_true",
        help="ignore the project .gitignore (hard excludes still apply)",
    )
    parser.add_argument(
        "--report",
        action="store_true",
        help="show the five files with the highest estimated token counts",
    )
    parser.add_argument(
        "--code-mode",
        choices=sorted(CODE_MODES),
        default=None,
        help="code outline handling (default: project config or full)",
    )
    parser.add_argument(
        "--budget",
        type=parse_budget,
        default=None,
        help="target maximum estimated tokens (for example 120k or 150000)",
    )
    parser.add_argument(
        "--focus",
        type=parse_focus,
        default=None,
        help="comma-separated case-insensitive path priorities",
    )
    parser.add_argument("--ai", action="store_true", help="enable AI manifest triage")
    parser.add_argument("--ai-summarize", action="store_true", help="summarize large files with the local AI endpoint")
    parser.add_argument("--symbol-summarize", action="store_true", help="summarize large non-focused symbols with the local AI endpoint")
    parser.add_argument("--ai-model", default=None, help="override the configured AI model")
    return parser


def _print_token_summary(stats: PackStats, report: bool) -> None:
    print(
        f"Tokens: ~{stats.est_tokens} processed / "
        f"~{stats.est_tokens_original} original"
    )
    if (report or stats.est_tokens > 50_000) and stats.top_files:
        print("Top 5 files by estimated tokens:")
        for path, tokens in stats.top_files:
            print(f"  {path}: ~{tokens} tokens")
    if stats.est_tokens > 150_000:
        print(
            f"warning: Bundle has ~{stats.est_tokens} processed tokens "
            "and may exceed typical context windows.",
            file=sys.stderr,
        )


def _run_pack(
    source: Path | None = None,
    output: Path | None = None,
    data_mode: str | None = None,
    sample_size: int | None = None,
    use_gitignore: bool = True,
    report: bool = False,
    code_mode: str | None = None,
    budget: int | None = None,
    focus: tuple[str, ...] | None = None,
    ai_triage: bool = False,
    ai_summarize: bool = False,
    symbol_summarize: bool = False,
    ai_model: str | None = None,
) -> int:
    try:
        source_path = (source or Path.cwd()).expanduser()
        if source_path.is_symlink() or not source_path.is_dir():
            raise ValueError(f"source is not a directory: {source_path}")
        source_path = source_path.resolve()
        config = load_config(source_path)
        output_path = (
            source_path / config.output if output is None else output.expanduser()
        )
        ai_config = config.ai
        if ai_model is not None:
            if not ai_model.strip():
                raise ValueError("ai model must be non-empty")
            ai_config = replace(ai_config, model=ai_model.strip())
        stats = PackStats()
        warnings = pack_project(
            source_path,
            output_path,
            data_mode=config.data_mode if data_mode is None else data_mode,
            sample_size=config.sample_size if sample_size is None else sample_size,
            overwrite=config.overwrite,
            use_gitignore=use_gitignore,
            exclude=config.exclude,
            stats=stats,
            code_mode=config.code_mode if code_mode is None else code_mode,
            budget=config.budget if budget is None else budget,
            focus=config.focus if focus is None else focus,
            ai_config=ai_config,
            ai_triage=ai_triage,
            ai_summarize=ai_summarize,
            symbol_summarize=symbol_summarize,
        )
        if ai_model is not None and not ai_triage and not ai_summarize and not symbol_summarize:
            warnings.append("--ai-model has no effect without --ai, --ai-summarize or --symbol-summarize")
    except (OSError, ValueError) as exc:
        print(f"boxit: error: {exc}", file=sys.stderr)
        return 1
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)
    print(f"Created {output_path}")
    _print_token_summary(stats, report)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(argv) if argv is not None else sys.argv[1:]
    args = _build_parser().parse_args(arguments)
    if args.version:
        print(f"boxit {__version__}")
        return 0
    return _run_pack(
        args.quelle,
        args.output,
        args.data_mode,
        args.sample_size,
        use_gitignore=not args.no_gitignore,
        report=args.report,
        code_mode=args.code_mode,
        budget=args.budget,
        focus=args.focus,
        ai_triage=args.ai,
        ai_summarize=args.ai_summarize,
        symbol_summarize=args.symbol_summarize,
        ai_model=args.ai_model,
    )


if __name__ == "__main__":
    raise SystemExit(main())
