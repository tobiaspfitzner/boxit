from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .budget import parse_budget, parse_focus
from .clipboard import copy_to_clipboard
from .config import load_config
from .languages import installed_languages
from .packager import DATA_MODES, PackStats, _absolute_root, pack_project
from .query import calc_project, read_project_file, split_routine_warnings


def _non_negative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if number < 0:
        raise argparse.ArgumentTypeError("must be greater than or equal to 0")
    return number


def _add_version(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--version", action="store_true", help="show version and exit")


def _add_pack_options(
    parser: argparse.ArgumentParser, *, compact: bool = False
) -> None:
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="output .txt file (default: project config or boxit.txt)",
    )
    parser.add_argument(
        "-c", "--copy", action="store_true", help="copy the generated bundle"
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="list all ignored/generated paths and warnings",
    )
    parser.add_argument(
        "--no-gitignore",
        action="store_true",
        help="ignore the project .gitignore (hard excludes still apply)",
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
        "--report",
        action="store_true",
        help="show the five files with the highest estimated token counts",
    )
    if compact:
        parser.add_argument(
            "-f",
            "--focus",
            type=parse_focus,
            default=None,
            help="comma-separated case-insensitive path priorities",
        )
        parser.add_argument(
            "--ai",
            action="store_true",
            help="use the AI strategy from the project config",
        )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="boxit",
        description="Pack the current project or a selected folder into AI-readable XML text.",
        epilog="commands: compact [dir] [budget], calc [dir], read <path> [symbol]",
    )
    parser.add_argument(
        "dir",
        type=Path,
        nargs="?",
        help="source project folder (default: current folder)",
    )
    _add_pack_options(parser)
    _add_version(parser)
    return parser


def _build_compact_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="boxit compact",
        description="Pack a project with code outlines and an optional token budget.",
    )
    parser.add_argument("dir", nargs="?", help="source directory, or a budget alone")
    parser.add_argument(
        "budget",
        nargs="?",
        help="target maximum estimated tokens (for example 120k or 150000)",
    )
    _add_pack_options(parser, compact=True)
    _add_version(parser)
    return parser


def _build_calc_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="boxit calc", description="Compare full and compact project token counts."
    )
    parser.add_argument(
        "dir",
        type=Path,
        nargs="?",
        help="source project folder (default: current folder)",
    )
    parser.add_argument("--exact", action="store_true", help="count exact tokens")
    parser.add_argument(
        "--encoding",
        default="o200k_base",
        help="tiktoken encoding for exact counts (default: o200k_base)",
    )
    parser.add_argument(
        "--json", dest="json_output", action="store_true", help="print JSON"
    )
    parser.add_argument(
        "--no-gitignore",
        action="store_true",
        help="ignore the project .gitignore (hard excludes still apply)",
    )
    _add_version(parser)
    return parser


def _build_read_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="boxit read", description="Read one project file or one of its symbols."
    )
    # Optional here so `boxit read --version` can be handled before validation.
    parser.add_argument("path", type=Path, nargs="?", help="project file to read")
    parser.add_argument("symbol", nargs="?", help="symbol name within the file")
    parser.add_argument("--root", type=Path, help="project root (default: current folder)")
    parser.add_argument(
        "--mode",
        choices=("auto", "outline", "full", "schema", "schema+sample"),
        default="auto",
        help="processing mode (default: auto)",
    )
    parser.add_argument(
        "--full", action="store_true", help="equivalent to --mode full"
    )
    parser.add_argument(
        "--list", dest="list_symbols", action="store_true", help="list symbols"
    )
    parser.add_argument(
        "--sample-size",
        type=_non_negative_int,
        default=None,
        help="maximum JSON/CSV sample items (default: project config)",
    )
    parser.add_argument(
        "--max-tokens",
        type=_non_negative_int,
        default=None,
        help="maximum estimated tokens to return",
    )
    parser.add_argument(
        "--json", dest="json_output", action="store_true", help="print structured JSON"
    )
    parser.add_argument(
        "--no-gitignore",
        action="store_true",
        help="ignore the project .gitignore (hard excludes still apply)",
    )
    _add_version(parser)
    return parser


def _format_version() -> str:
    languages = ", ".join(installed_languages()) or "none"
    return f"boxit {__version__} (languages: {languages})"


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


def _resolve_source(source: Path | None) -> Path:
    source_path = Path(source).expanduser() if source is not None else Path.cwd()
    if not source_path.is_dir():
        raise ValueError(f"source is not a directory: {source_path}")
    return _absolute_root(source_path, "source").resolve()


def _emit_warnings(warnings: list[str], verbose: bool = False) -> None:
    important, routine = split_routine_warnings(warnings)
    if verbose:
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
        return
    if routine:
        print(
            f"Skipped {len(routine)} ignored/generated paths (use -v to list)",
            file=sys.stderr,
        )
    for warning in important:
        print(f"warning: {warning}", file=sys.stderr)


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
    *,
    ai: bool = False,
    compact: bool = False,
    verbose: bool = False,
    copy: bool = False,
) -> int:
    try:
        source_path = _resolve_source(source)
        config = load_config(source_path)
        output_path = (
            source_path / config.output if output is None else output.expanduser()
        )
        if ai:
            strategy = config.ai.strategy
            ai_triage = strategy == "triage"
            ai_summarize = strategy == "summary"
            symbol_summarize = strategy == "symbol"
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
            budget=budget if budget is not None else config.budget,
            focus=config.focus if focus is None else focus,
            ai_config=config.ai,
            ai_triage=ai_triage,
            ai_summarize=ai_summarize,
            symbol_summarize=symbol_summarize,
        )
    except (OSError, ValueError) as exc:
        print(f"boxit: error: {exc}", file=sys.stderr)
        return 1

    _emit_warnings(warnings, verbose)
    print(f"Created {output_path}")
    _print_token_summary(stats, report)
    if copy:
        try:
            copy_to_clipboard(output_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"boxit: error: {exc}", file=sys.stderr)
            return 1
        print("Copied to clipboard")
    return 0


def _run_compact(args: argparse.Namespace) -> int:
    try:
        source: Path | None = None
        budget: int | None = None
        if args.dir is not None:
            first = Path(args.dir).expanduser()
            if args.budget is None and first.is_dir():
                source = Path(args.dir)
            elif args.budget is None:
                budget = parse_budget(args.dir)
            else:
                source = Path(args.dir)
                budget = parse_budget(args.budget)
        return _run_pack(
            source=source,
            output=args.output,
            data_mode=args.data_mode,
            sample_size=args.sample_size,
            use_gitignore=not args.no_gitignore,
            report=args.report,
            code_mode="outline",
            budget=budget,
            focus=args.focus,
            ai=args.ai,
            compact=True,
            verbose=args.verbose,
            copy=args.copy,
        )
    except (OSError, ValueError) as exc:
        print(f"boxit: error: {exc}", file=sys.stderr)
        return 1


def _print_calc_section(label: str, section: dict) -> None:
    print(f"Top 5 files ({label}):")
    top_files = section.get("top_files", [])
    if not top_files:
        print("  (none)")
    for item in top_files[:5]:
        print(f"  {item['path']}: ~{item['est_tokens']} tokens")
    print(f"Type distribution ({label}):")
    by_type = section.get("by_type", [])
    if not by_type:
        print("  (none)")
    for item in by_type:
        print(f"  {item['extension']}: ~{item['est_tokens']} tokens")


def _format_ms(value: float | None) -> str:
    return f"{value:.2f}" if value is not None else "-"


def _print_calc(result: dict) -> None:
    full = result["full"]
    compact = result["compact"]
    print("Mode     Files  Estimated  Exact  Est ms  Exact ms")
    for label, section in (("full", full), ("compact", compact)):
        exact = section.get("exact_tokens")
        print(
            f"{label:<8} {section.get('file_count', 0):>5}  "
            f"{section.get('est_tokens', 0):>9}  "
            f"{str(exact) if exact is not None else '-':>5}  "
            f"{_format_ms(section.get('est_ms')):>6}  "
            f"{_format_ms(section.get('exact_ms')):>6}"
        )
    diff_est = full.get("est_tokens", 0) - compact.get("est_tokens", 0)
    diff_exact = None
    if full.get("exact_tokens") is not None and compact.get("exact_tokens") is not None:
        diff_exact = full["exact_tokens"] - compact["exact_tokens"]
    diff_text = f"Diff: ~{diff_est} estimated tokens"
    if diff_exact is not None:
        diff_text += f", ~{diff_exact} exact tokens"
    if result.get("diff_pct") is not None:
        basis = "exact" if full.get("exact_tokens") is not None else "estimated"
        diff_text += f" ({result['diff_pct']}% {basis} fewer)"
    print(diff_text)
    full_exact_time = (
        f" / {full['exact_ms']:.2f} ms exact"
        if full.get("exact_ms") is not None
        else ""
    )
    compact_exact_time = (
        f" / {compact['exact_ms']:.2f} ms exact"
        if compact.get("exact_ms") is not None
        else ""
    )
    print(
        f"Time: full {full.get('est_ms', 0):.2f} ms estimated{full_exact_time}; "
        f"compact {compact.get('est_ms', 0):.2f} ms estimated{compact_exact_time}"
    )
    _print_calc_section("full", full)
    _print_calc_section("compact", compact)


def _run_calc(args: argparse.Namespace) -> int:
    try:
        source = _resolve_source(args.dir)
        result = calc_project(
            source,
            exact=args.exact,
            encoding=args.encoding,
            use_gitignore=not args.no_gitignore,
        )
        warnings = list(
            dict.fromkeys(
                result["full"].get("warnings", [])
                + result["compact"].get("warnings", [])
            )
        )
        _emit_warnings(warnings)
        if args.json_output:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            _print_calc(result)
        return 0
    except (OSError, ValueError) as exc:
        print(f"boxit: error: {exc}", file=sys.stderr)
        return 1


def _print_symbols(symbols: list[dict]) -> None:
    for symbol in symbols:
        details = []
        if symbol.get("kind") is not None:
            details.append(str(symbol["kind"]))
        if symbol.get("start_line") is not None and symbol.get("end_line") is not None:
            details.append(f"lines {symbol['start_line']}-{symbol['end_line']}")
        if symbol.get("est_tokens") is not None:
            details.append(f"~{symbol['est_tokens']} tok")
        suffix = f" ({', '.join(details)})" if details else ""
        print(f"{symbol.get('name', '?')}{suffix}")


def _run_read(args: argparse.Namespace) -> int:
    if args.version:
        print(_format_version())
        return 0
    if args.path is None:
        _build_read_parser().error("the following arguments are required: path")
    try:
        root = args.root if args.root is not None else Path.cwd()
        result = read_project_file(
            root,
            args.path,
            symbol=args.symbol,
            mode="full" if args.full else args.mode,
            sample_size=args.sample_size,
            max_tokens=args.max_tokens,
            list_symbols_only=args.list_symbols,
            use_gitignore=not args.no_gitignore,
        )
        _emit_warnings(result.get("warnings", []))
        if args.json_output:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.list_symbols:
            _print_symbols(result.get("symbols", []))
            return 0

        path = result.get("path", args.path)
        tokens = result.get("est_tokens", 0)
        if args.symbol is not None or result.get("mode") == "symbol":
            symbol = result.get("symbol", args.symbol)
            start = result.get("start_line")
            end = result.get("end_line")
            if start is not None and end is not None:
                header = f"# {path} ({symbol}, lines {start}-{end}, ~{tokens} tok)"
            else:
                header = f"# {path} ({symbol}, {result.get('mode')}, ~{tokens} tok)"
        else:
            header = f"# {path} ({result.get('mode')}, ~{tokens} tok)"
        print(header)
        content = result.get("content")
        if content is not None:
            print(content)
        return 0
    except (OSError, ValueError) as exc:
        print(f"boxit: error: {exc}", file=sys.stderr)
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(argv) if argv is not None else sys.argv[1:]
    command = arguments[0] if arguments else None
    if command == "compact":
        args = _build_compact_parser().parse_args(arguments[1:])
        if args.version:
            print(_format_version())
            return 0
        return _run_compact(args)
    if command == "calc":
        args = _build_calc_parser().parse_args(arguments[1:])
        if args.version:
            print(_format_version())
            return 0
        return _run_calc(args)
    if command == "read":
        return _run_read(_build_read_parser().parse_args(arguments[1:]))
    if command == "pack":
        _build_parser().error("unrecognized command 'pack'; use boxit [dir]")

    args = _build_parser().parse_args(arguments)
    if args.version:
        print(_format_version())
        return 0
    return _run_pack(
        args.dir,
        args.output,
        args.data_mode,
        args.sample_size,
        use_gitignore=not args.no_gitignore,
        report=args.report,
        verbose=args.verbose,
        copy=args.copy,
    )


if __name__ == "__main__":
    raise SystemExit(main())
