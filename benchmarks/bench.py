#!/usr/bin/env python3
"""Small, reproducible information-density benchmarks for boxit."""
from __future__ import annotations

import argparse
import ast
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import warnings
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from boxit.ai import DEFAULT_ENDPOINT, DEFAULT_TIMEOUT  # noqa: E402
from boxit.budget import parse_budget, parse_focus  # noqa: E402
from boxit.config import PackConfig, load_config  # noqa: E402
from boxit.outline import JS_TS_SUFFIXES, OUTLINE_SUFFIXES  # noqa: E402
from boxit.packager import PackStats, pack_project  # noqa: E402
from boxit.symbols import _js_symbols  # noqa: E402
from boxit.js_lexer import mask_js  # noqa: E402

DEFAULT_MODES = ("full", "outline")
FIXED_MODES = {"full", "outline", "focus-outline", "symbol-summarize"}
ACTION_NAMES = (
    "included",
    "outline",
    "summarized",
    "symbol-summary",
    "metadata",
    "skipped",
)
CODE_SUFFIXES = OUTLINE_SUFFIXES | {".mts", ".cts"}
JS_DECL = (
    r"(?:function\s*\*?\s*|class\s+|const\s+|let\s+|var\s+|"
    r"interface\s+|type\s+|enum\s+|namespace\s+)"
)
EXPORT_RE = re.compile(
    r"\bexport\s+(?:default\s+)?(?:(?:async|abstract|declare)\s+)*"
    + JS_DECL
    + r"([A-Za-z_$][\w$]*)"
)
DECL_RE = re.compile(
    r"(?<![\w$])(?:export\s+)?(?:default\s+)?(?:(?:async|abstract|declare)\s+)*"
    + JS_DECL
    + r"([A-Za-z_$][\w$]*)"
)
EXPORT_LIST_RE = re.compile(r"\bexport\s*\{([^}]*)\}", re.DOTALL)
EXPORT_NAME_RE = re.compile(
    r"^\s*([A-Za-z_$][\w$]*)(?:\s+as\s+([A-Za-z_$][\w$]*))?\s*$"
)
PY_DECL_RE = re.compile(r"(?m)^\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_]\w*)")
IDENTIFIER_RE = re.compile(r"[\w$]+")


def _nonnegative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if number < 0:
        raise argparse.ArgumentTypeError("must be greater than or equal to 0")
    return number


def _positive_float(value: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise argparse.ArgumentTypeError("must be a positive number") from exc
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be a positive number")
    return number


def _parse_modes(value: str) -> list[str]:
    modes: list[str] = []
    for raw in value.split(","):
        mode = raw.strip()
        if not mode:
            continue
        if mode not in FIXED_MODES:
            if not mode.startswith("budget-") or not mode[len("budget-") :]:
                raise ValueError(f"unknown benchmark mode: {mode}")
            # Reuse boxit's budget parser for validation and dynamic N/k forms.
            parse_budget(mode[len("budget-") :])
        if mode not in modes:
            modes.append(mode)
    if not modes:
        raise ValueError("at least one benchmark mode is required")
    return modes


def _mode_options(
    mode: str, focus: tuple[str, ...], config: PackConfig, endpoint: str, model: str | None
):
    code_mode = "full"
    budget = None
    mode_focus: tuple[str, ...] = ()
    symbol_summarize = False
    if mode == "outline":
        code_mode = "outline"
    elif mode == "focus-outline":
        code_mode = "outline"
        mode_focus = focus
    elif mode.startswith("budget-"):
        budget = mode[len("budget-") :]
        mode_focus = focus
    elif mode == "symbol-summarize":
        symbol_summarize = True
        mode_focus = focus
    ai_config = config.ai
    if symbol_summarize:
        ai_config = replace(
            ai_config,
            endpoint=endpoint,
            model=model or ai_config.model,
            cache=False,
        )
    return code_mode, budget, mode_focus, ai_config, symbol_summarize


def _run_mode(
    target: Path,
    mode: str,
    config: PackConfig,
    *,
    focus: tuple[str, ...],
    endpoint: str,
    model: str | None,
    output: Path,
    symbol_override: bool | None = None,
    timeout: float | None = None,
) -> tuple[dict[str, Any], str, ET.Element | None]:
    code_mode, budget, mode_focus, ai_config, symbol_summarize = _mode_options(
        mode, focus, config, endpoint, model
    )
    if timeout is not None:
        ai_config = replace(ai_config, timeout=timeout)
    if symbol_override is not None:
        symbol_summarize = symbol_override
    stats = PackStats()
    started = time.perf_counter()
    warnings = pack_project(
        target,
        output,
        data_mode=config.data_mode,
        sample_size=config.sample_size,
        overwrite="error",
        use_gitignore=True,
        exclude=config.exclude,
        stats=stats,
        code_mode=code_mode,
        budget=budget,
        focus=mode_focus,
        ai_config=ai_config,
        symbol_summarize=symbol_summarize,
    )
    root = ET.parse(output).getroot()
    manifest = root.find("manifest")
    files = root.find("files")
    entries = list(manifest) if manifest is not None else []
    contents: list[str] = []
    if files is not None:
        for file_element in files:
            content = file_element.find("content")
            if content is not None:
                contents.append("".join(content.itertext()))
    content_text = "\n".join(contents)
    actions: Counter[str] = Counter({name: 0 for name in ACTION_NAMES})
    code_files = 0
    fallbacks = 0
    for entry in entries:
        action = entry.attrib.get("action", "included")
        reason = entry.attrib.get("reason", "")
        normalized = "symbol-summary" if "symbol summary" in reason.casefold() else action
        actions[normalized] += 1
        if (
            Path(entry.attrib.get("path", "")).suffix.lower() in CODE_SUFFIXES
            and action not in {"skipped", "excluded", "error"}
        ):
            code_files += 1
            if "fallback to full" in reason.casefold():
                fallbacks += 1
    processed = stats.est_tokens
    original = stats.est_tokens_original
    savings = ((original - processed) / original * 100) if original else 0.0
    record: dict[str, Any] = {
        "mode": mode,
        "status": "ok",
        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        "est_tokens_processed": processed,
        "est_tokens_original": original,
        "savings_pct": round(savings, 2),
        "actions": dict(actions),
        "code_fallback_rate": round(fallbacks / code_files, 4) if code_files else 0.0,
        "symbol_retention_pct": None,
        "warnings": warnings,
    }
    return record, content_text, files


def _python_names(text: str) -> set[str]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(text.removeprefix("\ufeff"))
    except (SyntaxError, ValueError):
        return set(PY_DECL_RE.findall(text))
    names = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(target, ast.Name) and target.id == "__all__" for target in targets):
                value = node.value
                if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
                    names.update(
                        element.value
                        for element in value.elts
                        if isinstance(element, ast.Constant) and isinstance(element.value, str)
                    )
    return names


def _js_names(text: str, path: Path) -> set[str]:
    names: set[str] = set()
    try:
        pending = list(_js_symbols(text, path.name, ()))
        while pending:
            symbol = pending.pop()
            names.add(symbol.name)
            names.add(symbol.name.rsplit(".", 1)[-1])
            pending.extend(symbol.children)
    except (ValueError, SyntaxError, RecursionError, KeyError, IndexError):
        # shortcut: unsupported JS/TS uses the deterministic regex fallback.
        pass
    try:
        masked = mask_js(text)
    except (ValueError, SyntaxError, RecursionError):
        masked = text
    names.update(EXPORT_RE.findall(masked))
    names.update(DECL_RE.findall(masked))
    for group in EXPORT_LIST_RE.findall(masked):
        for item in group.split(","):
            match = EXPORT_NAME_RE.match(item)
            if match:
                local, exported = match.groups()
                names.add(local if exported == "default" else exported or local)
    return {name for name in names if name and name != "anonymous"}


def _symbol_names(files_root: ET.Element | None) -> set[str]:
    names: set[str] = set()
    if files_root is None:
        return names
    for file_element in files_root:
        path = Path(file_element.attrib.get("path", ""))
        content = file_element.find("content")
        if content is None:
            continue
        text = "".join(content.itertext())
        suffix = path.suffix.lower()
        if suffix == ".py":
            names.update(_python_names(text))
        elif suffix in JS_TS_SUFFIXES:
            names.update(_js_names(text, path))
    return names


def _retention(content_text: str, names: set[str]) -> float:
    if not names:
        return 100.0
    tokens = set(IDENTIFIER_RE.findall(content_text))
    retained = 0
    fallbacks = []
    for name in names:
        if IDENTIFIER_RE.fullmatch(name):
            retained += name in tokens
        else:
            fallbacks.append(
                re.compile(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])")
            )
    retained += sum(pattern.search(content_text) is not None for pattern in fallbacks)
    return round(retained / len(names) * 100, 2)


def _completion_url(endpoint: str) -> str:
    if any(char.isspace() for char in endpoint):
        raise ValueError("invalid AI endpoint")
    parsed = urlparse(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("invalid AI endpoint")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("AI endpoint must not contain credentials, query, or fragment")
    base = endpoint.rstrip("/")
    return base if base.endswith("/chat/completions") else base + "/chat/completions"


def _post_json(
    endpoint: str, payload: dict[str, Any], timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    api_key = os.environ.get("BOXIT_AI_API_KEY")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = Request(
        _completion_url(endpoint),
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("invalid AI response")
    return data


def _response_text(response: dict[str, Any]) -> str:
    choices = response.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            return message["content"]
        if isinstance(choices[0].get("text"), str):
            return choices[0]["text"]
    raise ValueError("invalid AI response content")


def _load_qa(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("QA file must contain a JSON list")
    questions: list[dict[str, Any]] = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError(f"QA item {index} must be an object")
        required = {"id", "level", "question", "must_mention", "reference_answer"}
        if not required.issubset(item):
            raise ValueError(f"QA item {index} misses {sorted(required - set(item))}")
        if not all(isinstance(item[key], str) for key in ("id", "question", "reference_answer")):
            raise ValueError(f"QA item {index} has invalid text fields")
        if not isinstance(item["must_mention"], list) or not all(
            isinstance(term, str) for term in item["must_mention"]
        ):
            raise ValueError(f"QA item {index} must_mention must be a string list")
        questions.append(item)
    return questions


def _qa_request(content: str, question: dict[str, Any], model: str) -> dict[str, Any]:
    prompt = (
        "Answer the question using only the supplied boxit bundle. "
        "Be concise and do not invent facts.\n\n"
        f"Bundle:\n{content}\n\nQuestion: {question['question']}"
    )
    return {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "stream": False,
    }


def _judge_request(question: dict[str, Any], answer: str, model: str) -> dict[str, Any]:
    prompt = (
        "Judge the answer against the reference. Return only 0, 1, or 2.\n"
        f"Question: {question['question']}\n"
        f"Must mention: {question['must_mention']}\n"
        f"Reference: {question['reference_answer']}\n"
        f"Answer: {answer}"
    )
    return {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "stream": False,
    }


def _judge_score(text: str) -> int | None:
    match = re.fullmatch(r"\s*([012])(?:\s*[.!]?\s*)", text)
    return int(match.group(1)) if match else None


def _evaluate_qa(
    content: str,
    questions: list[dict[str, Any]],
    *,
    endpoint: str,
    model: str,
    judge: bool,
    processed: int,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[dict[str, Any], float | None, float | None, list[str]]:
    results: list[dict[str, Any]] = []
    warnings: list[str] = []
    for question in questions:
        result: dict[str, Any] = {
            "id": question["id"],
            "status": "ok",
            "answer": None,
            "base_score": None,
            "missing_must_mention": list(question["must_mention"]),
            "judge_score": None,
        }
        try:
            answer = _response_text(
                _post_json(endpoint, _qa_request(content, question, model), timeout=timeout)
            )
        except (OSError, ValueError, TypeError) as exc:
            result["status"] = "error"
            result["error"] = str(exc)
            warnings.append(f"QA {question['id']}: {exc}")
        else:
            result["answer"] = answer
            folded = answer.casefold()
            missing = [term for term in question["must_mention"] if term.casefold() not in folded]
            terms = question["must_mention"]
            result["missing_must_mention"] = missing
            result["base_score"] = round((len(terms) - len(missing)) / len(terms), 4) if terms else 1.0
            if judge:
                try:
                    judge_text = _response_text(
                        _post_json(
                            endpoint, _judge_request(question, answer, model), timeout=timeout
                        )
                    )
                except (OSError, ValueError, TypeError) as exc:
                    result["judge_error"] = str(exc)
                    warnings.append(f"QA {question['id']} judge: {exc}")
                else:
                    result["judge_score"] = _judge_score(judge_text)
                    if result["judge_score"] is None:
                        warnings.append(f"QA {question['id']}: invalid judge score")
        results.append(result)
    scores = [item["base_score"] for item in results if item["status"] == "ok"]
    complete = len(scores) == len(results) and bool(results)
    score = round(sum(scores) / len(scores), 4) if complete else None
    efficiency = round(score / (processed / 100000), 4) if score is not None and processed else None
    judge_scores = [item["judge_score"] for item in results if item["judge_score"] is not None]
    qa: dict[str, Any] = {
        "status": "error" if any(item["status"] == "error" for item in results) else "ok",
        "questions": results,
    }
    if judge:
        qa["judge_score"] = round(sum(judge_scores) / len(judge_scores), 4) if judge_scores else None
    return qa, score, efficiency, warnings


def _git_head(target: Path) -> str:
    for cwd in (target, REPO_ROOT):
        try:
            result = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=cwd,
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.stdout.strip():
                return result.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            continue
    return "unknown"


def _aggregate(records: dict[str, dict[str, Any]], key: str) -> float | None:
    values = [record[key] for record in records.values() if isinstance(record.get(key), (int, float))]
    return round(sum(values) / len(values), 4) if values else None


def _md(value: object) -> str:
    if value is None:
        return "—"
    return str(value).replace("|", "\\|").replace("\n", " ")


def _number(value: object, digits: int = 2) -> str:
    if not isinstance(value, (int, float)):
        return "—"
    if isinstance(value, int) or float(value).is_integer():
        return str(int(value))
    return f"{value:.{digits}f}".rstrip("0").rstrip(".")


def _table(records: dict[str, dict[str, Any]]) -> str:
    lines = [
        "| Mode | Status | ms | Tokens | Savings % | Fallback % | Symbols % | QA score | Efficiency |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for mode, record in records.items():
        lines.append(
            "| "
            + " | ".join(
                [
                    _md(mode),
                    _md(record.get("status")),
                    _number(record.get("duration_ms")),
                    _number(record.get("est_tokens_processed")),
                    _number(record.get("savings_pct")),
                    _number(record.get("code_fallback_rate") * 100 if isinstance(record.get("code_fallback_rate"), (int, float)) else None),
                    _number(record.get("symbol_retention_pct")),
                    _number(record.get("qa_score"), 4),
                    _number(record.get("efficiency"), 4),
                ]
            )
            + " |"
        )
    return "\n".join(lines)


def _write_report(path: Path, snapshot: dict[str, Any]) -> None:
    records = snapshot["modes"]
    lines = [
        f"# boxit benchmark: {snapshot['target']}",
        "",
        f"- Git: `{snapshot.get('git_head', 'unknown')}`",
        f"- Timestamp: {snapshot.get('timestamp', '')}",
        f"- Overall QA score: {_number(snapshot.get('qa_score'), 4)}",
        f"- Overall efficiency: {_number(snapshot.get('efficiency'), 4)}",
        "",
        _table(records),
    ]
    for mode, record in records.items():
        qa = record.get("qa")
        if not isinstance(qa, dict):
            continue
        lines.extend(["", f"## QA: {mode}", ""])
        for question in qa.get("questions", []):
            lines.extend(
                [
                    f"### {question.get('id', 'question')}",
                    "",
                    f"Status: {question.get('status', 'unknown')}",
                    f"Missing must_mention: {', '.join(question.get('missing_must_mention', [])) or 'none'}",
                    f"Base score: {_number(question.get('base_score'), 4)}",
                    f"Judge score: {_number(question.get('judge_score'))}",
                    "",
                    "Answer:",
                    "",
                    str(question.get("answer") or question.get("error") or "—"),
                    "",
                ]
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _run_command(args: argparse.Namespace) -> int:
    if args.qa and not args.model:
        raise ValueError("--model is required with --qa")
    questions = _load_qa(args.qa) if args.qa else []
    target = args.target_dir.expanduser()
    if target.is_symlink() or not target.is_dir():
        raise ValueError(f"target is not a directory: {target}")
    target = target.resolve()
    config = load_config(target)
    modes = _parse_modes(args.modes)
    focus = parse_focus(args.focus)
    records: dict[str, dict[str, Any]] = {}
    contents: dict[str, str] = {}
    full_files: ET.Element | None = None
    with tempfile.TemporaryDirectory(prefix="boxit-bench-") as temporary:
        temp = Path(temporary)
        active_modes = [
            mode for mode in modes if mode != "symbol-summarize" or bool(args.qa)
        ]
        for mode in modes:
            if mode not in active_modes:
                records[mode] = {
                    "mode": mode,
                    "status": "ai_opt_in_required",
                    "duration_ms": None,
                    "est_tokens_processed": None,
                    "est_tokens_original": None,
                    "savings_pct": None,
                    "actions": {name: 0 for name in ACTION_NAMES},
                    "code_fallback_rate": None,
                    "symbol_retention_pct": None,
                    "qa_score": None,
                    "efficiency": None,
                    "warnings": ["symbol-summarize requires --qa"],
                }
                continue
            if mode == "symbol-summarize" and args.qa:
                preflight, preflight_content, _ = _run_mode(
                    target,
                    mode,
                    config,
                    focus=focus,
                    endpoint=args.endpoint,
                    model=args.model,
                    timeout=args.timeout,
                    output=temp / f"{len(records)}-{mode}-preflight.txt",
                    symbol_override=False,
                )
                if preflight["est_tokens_processed"] > args.max_context_tokens:
                    preflight["status"] = "context_exceeded"
                    preflight["qa"] = {"status": "context_exceeded", "questions": []}
                    preflight["qa_score"] = None
                    preflight["efficiency"] = None
                    records[mode] = preflight
                    contents[mode] = preflight_content
                    continue
            record, content, files = _run_mode(
                target,
                mode,
                config,
                focus=focus,
                endpoint=args.endpoint,
                model=args.model,
                timeout=args.timeout,
                output=temp / f"{len(records)}-{mode}.txt",
            )
            records[mode] = record
            contents[mode] = content
            if mode == "full":
                full_files = files
        if active_modes:
            if full_files is None:
                _, _, full_files = _run_mode(
                    target,
                    "full",
                    config,
                    focus=(),
                    endpoint=args.endpoint,
                    model=args.model,
                    timeout=args.timeout,
                    output=temp / "symbol-basis-full.txt",
                )
            names = _symbol_names(full_files)
            for mode in active_modes:
                records[mode]["symbol_retention_pct"] = _retention(contents[mode], names)
        if args.qa:
            for mode, record in records.items():
                if record["status"] == "ai_opt_in_required":
                    continue
                if record["est_tokens_processed"] > args.max_context_tokens:
                    record["status"] = "context_exceeded"
                    record["qa"] = {"status": "context_exceeded", "questions": []}
                    record["qa_score"] = None
                    record["efficiency"] = None
                    continue
                qa, score, efficiency, warnings = _evaluate_qa(
                    contents[mode],
                    questions,
                    endpoint=args.endpoint,
                    model=args.model or "",
                    judge=args.judge,
                    processed=record["est_tokens_processed"],
                    timeout=args.timeout,
                )
                record["qa"] = qa
                record["qa_score"] = score
                record["efficiency"] = efficiency
                record["warnings"].extend(warnings)
        else:
            for record in records.values():
                record.setdefault("qa_score", None)
                record.setdefault("efficiency", None)
    snapshot: dict[str, Any] = {
        "version": 1,
        "git_head": _git_head(target),
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "target": target.name,
        "target_dir": str(target),
        "modes": records,
        "qa_score": _aggregate(records, "qa_score"),
        "efficiency": _aggregate(records, "efficiency"),
    }
    if args.save:
        args.save.parent.mkdir(parents=True, exist_ok=True)
        args.save.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.report_md:
        _write_report(args.report_md, snapshot)
    if args.qa:
        print(f"Overall QA score: {_number(snapshot['qa_score'], 4)}")
        print(f"Overall efficiency: {_number(snapshot['efficiency'], 4)}")
    print(_table(records))
    return 0


def _mode_map(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    modes = snapshot.get("modes", {})
    if isinstance(modes, dict):
        return modes
    if isinstance(modes, list):
        return {item["mode"]: item for item in modes if isinstance(item, dict) and "mode" in item}
    raise ValueError("snapshot modes must be an object or list")


def _delta(before: object, after: object) -> float | int | None:
    if not isinstance(before, (int, float)) or not isinstance(after, (int, float)):
        return None
    return after - before


def _compare_rows(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    left, right = _mode_map(before), _mode_map(after)
    fields = (
        ("est_tokens_processed", "tokens"),
        ("savings_pct", "savings"),
        ("code_fallback_rate", "fallback"),
        ("symbol_retention_pct", "retention"),
        ("qa_score", "qa"),
        ("efficiency", "efficiency"),
    )
    rows = []
    for mode in sorted(set(left) | set(right)):
        a, b = left.get(mode, {}), right.get(mode, {})
        row = {"mode": mode}
        for key, label in fields:
            row[label] = _delta(a.get(key), b.get(key))
        rows.append(row)
    return rows


def _compare_table(rows: list[dict[str, Any]]) -> str:
    lines = [
        "| Mode | Tokens Δ | Savings Δ | Fallback Δ | Retention Δ | QA Δ | Efficiency Δ |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        values = []
        for key in ("tokens", "savings", "fallback", "retention", "qa", "efficiency"):
            value = row[key]
            values.append("—" if value is None else f"{value:+.4f}".rstrip("0").rstrip("."))
        lines.append("| " + " | ".join([_md(row["mode"]), *values]) + " |")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bench.py", description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    run = subcommands.add_parser("run", help="run deterministic and optional QA benchmarks")
    run.add_argument("target_dir", type=Path)
    run.add_argument("--modes", default=",".join(DEFAULT_MODES), help="comma-separated modes")
    run.add_argument("--focus", default="", help="comma-separated focus terms")
    run.add_argument("--save", type=Path, help="write a JSON snapshot")
    run.add_argument("--report-md", type=Path, help="write a Markdown report")
    run.add_argument("--qa", type=Path, help="opt-in QA JSON list")
    run.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    run.add_argument("--model", help="required with --qa")
    run.add_argument(
        "--timeout", type=_positive_float, default=DEFAULT_TIMEOUT, help="AI request timeout in seconds"
    )
    run.add_argument("--max-context-tokens", type=_nonnegative_int, default=128000)
    run.add_argument("--judge", action="store_true", help="enable a 0/1/2 LLM judge")
    compare = subcommands.add_parser("compare", help="compare two JSON snapshots")
    compare.add_argument("run_a", type=Path)
    compare.add_argument("run_b", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "run":
            return _run_command(args)
        before = json.loads(args.run_a.read_text(encoding="utf-8"))
        after = json.loads(args.run_b.read_text(encoding="utf-8"))
        if not isinstance(before, dict) or not isinstance(after, dict):
            raise ValueError("snapshots must be JSON objects")
        print(_compare_table(_compare_rows(before, after)))
        return 0
    except (OSError, ValueError, TypeError, ET.ParseError, json.JSONDecodeError) as exc:
        print(f"bench: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
