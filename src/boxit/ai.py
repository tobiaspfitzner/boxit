from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from http.client import InvalidURL
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

DEFAULT_ENDPOINT = "http://127.0.0.1:11434/v1"
DEFAULT_MODEL = "llama3.2"
DEFAULT_SUMMARIZE_OVER_TOKENS = 12000
DEFAULT_TIMEOUT = 30.0
ALLOWED_TRIAGE_ACTIONS = frozenset({"full", "outline", "summary", "metadata"})


@dataclass(frozen=True)
class AIConfig:
    endpoint: str = DEFAULT_ENDPOINT
    model: str = DEFAULT_MODEL
    summarize_over_tokens: int = DEFAULT_SUMMARIZE_OVER_TOKENS
    cache: bool = True
    timeout: float = DEFAULT_TIMEOUT
    symbol_min_tokens: int = 400
    workers: int = 4
    cache_dir: str = ".boxit/cache"
    strategy: str = "symbol"


class AIError(Exception):
    """Expected AI request, response, or cache validation failure."""


def parse_ai_config(data: object) -> AIConfig:
    if not isinstance(data, dict):
        raise ValueError("[ai] must be a TOML table")
    allowed = {"endpoint", "model", "summarize_over_tokens", "cache", "symbol_min_tokens", "workers", "cache_dir", "timeout", "strategy"}
    unknown = set(data) - allowed
    if unknown:
        raise ValueError(f"unknown [ai] config keys: {', '.join(sorted(unknown))}")
    endpoint = data.get("endpoint", DEFAULT_ENDPOINT)
    model = data.get("model", DEFAULT_MODEL)
    strategy = data.get("strategy", "symbol")
    threshold = data.get("summarize_over_tokens", DEFAULT_SUMMARIZE_OVER_TOKENS)
    cache = data.get("cache", True)
    timeout = data.get("timeout", DEFAULT_TIMEOUT)
    symbol_min_tokens = data.get("symbol_min_tokens", 400)
    workers = data.get("workers", 4)
    cache_dir = data.get("cache_dir", ".boxit/cache")
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise ValueError("ai endpoint must be a non-empty string")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("ai model must be a non-empty string")
    if not isinstance(strategy, str) or strategy not in {"symbol", "triage", "summary"}:
        raise ValueError("strategy must be one of: symbol, triage, summary")
    if type(threshold) is not int or threshold < 0:
        raise ValueError("summarize_over_tokens must be a non-negative integer")
    if type(cache) is not bool:
        raise ValueError("cache must be a boolean")
    if type(timeout) not in (int, float):
        raise ValueError("timeout must be a positive number")
    try:
        timeout = float(timeout)
    except (OverflowError, ValueError) as exc:
        raise ValueError("timeout must be a positive number") from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be a positive number")
    if type(symbol_min_tokens) is not int or symbol_min_tokens < 0:
        raise ValueError("symbol_min_tokens must be a non-negative integer")
    if type(workers) is not int or workers < 1:
        raise ValueError("workers must be a positive integer")
    if not isinstance(cache_dir, str):
        raise ValueError("cache_dir must be a non-empty relative path")
    cache_dir = cache_dir.strip()
    if not cache_dir:
        raise ValueError("cache_dir must be a non-empty relative path")
    cache_path = Path(cache_dir)
    if cache_path.is_absolute() or ".." in cache_path.parts:
        raise ValueError("cache_dir must stay relative to the project")
    if cache_path == Path("."):
        raise ValueError("cache_dir must name a project subdirectory")
    return AIConfig(
        endpoint=endpoint.strip(),
        model=model.strip(),
        summarize_over_tokens=threshold,
        cache=cache,
        timeout=timeout,
        symbol_min_tokens=symbol_min_tokens,
        workers=workers,
        cache_dir=cache_dir,
        strategy=strategy,
    )


def _endpoint_url(config: AIConfig) -> str:
    if any(char.isspace() for char in config.endpoint):
        raise AIError("invalid AI endpoint")
    try:
        parsed = urlparse(config.endpoint)
        parsed.port
    except ValueError as exc:
        raise AIError("invalid AI endpoint") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise AIError("invalid AI endpoint")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise AIError("AI endpoint must not contain credentials, query, or fragment")
    base = config.endpoint.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def _cache_key(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _valid_response(validator, data: dict) -> bool:
    if validator is None:
        return True
    try:
        return bool(validator(data))
    except (AIError, ValueError, TypeError, json.JSONDecodeError):
        return False


def _request_json(
    config: AIConfig,
    payload: dict,
    cache_key: str,
    cache_dir: Path,
    validator=None,
    source_root: Path | None = None,
) -> dict:
    if source_root is None:
        source_root = cache_dir.parent.parent.resolve()
    else:
        source_root = source_root.resolve()
    resolved_cache_dir = cache_dir.resolve()
    if cache_dir.is_symlink() or not resolved_cache_dir.is_relative_to(source_root):
        raise AIError("AI cache directory must stay inside the project and not be a symlink")
    cache_path = cache_dir / f"{cache_key}.json"
    if cache_path.is_symlink():
        raise AIError("AI cache file must not be a symlink")
    if config.cache and cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and _valid_response(validator, cached):
                return cached
        except (OSError, UnicodeError, ValueError):
            pass

    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    api_key = os.environ.get("BOXIT_AI_API_KEY")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        request = Request(
            _endpoint_url(config),
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urlopen(request, timeout=config.timeout) as response:
            raw = response.read()
        try:
            data = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise AIError(f"JSON decode error: {exc.msg}") from exc
        except UnicodeError as exc:
            raise AIError("invalid AI response encoding") from exc
        if not isinstance(data, dict):
            raise AIError("invalid AI response: expected JSON object")
        if validator is not None:
            try:
                valid = validator(data)
            except AIError:
                raise
            except Exception as exc:
                raise AIError(f"invalid AI response: {exc}") from exc
            if valid is False:
                raise AIError("invalid AI response")
    except AIError:
        raise
    except HTTPError as exc:
        raise AIError(f"HTTP {exc.code}: {exc.reason}") from exc
    except TimeoutError as exc:
        raise AIError("timeout") from exc
    except URLError as exc:
        reason = exc.reason
        if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
            raise AIError("timeout") from exc
        raise AIError(f"AI request failed: {reason}") from exc
    except UnicodeError as exc:
        raise AIError("invalid AI response encoding") from exc
    except (OSError, ValueError, TypeError, InvalidURL) as exc:
        raise AIError(f"AI request failed: {exc}") from exc

    if config.cache:
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(dir=cache_dir, prefix=".tmp-", suffix=".json")
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False)
            os.replace(temporary, cache_path)
        except OSError:
            pass
    return data


def _extract_content(response: dict) -> str:
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices:
        raise AIError("invalid AI response choices")
    first = choices[0]
    if not isinstance(first, dict):
        raise AIError("invalid AI response choice")
    message = first.get("message")
    if isinstance(message, dict) and isinstance(message.get("content"), str):
        return message["content"]
    if isinstance(first.get("text"), str):
        return first["text"]
    raise AIError("invalid AI response content")


_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)


def _json_source(text: str) -> str:
    stripped = text.strip()
    fence = _JSON_FENCE_RE.search(stripped)
    return fence.group(1).strip() if fence else stripped


def _looks_like_json(text: str) -> bool:
    stripped = _json_source(text).lstrip()
    return stripped.startswith(("{", "["))


def _load_json(text: str, validator=None) -> object:
    source = _json_source(text)
    last_error: json.JSONDecodeError | None = None
    first_value = None
    found = False

    def consider(value: object) -> tuple[object, bool]:
        nonlocal first_value, found
        if not found:
            first_value = value
            found = True
        if validator is None:
            return value, True
        try:
            return value, bool(validator(value))
        except Exception:
            return value, False

    decoder = json.JSONDecoder()
    starts = [index for index, char in enumerate(source) if char == "{"]
    for start in starts[:20]:
        try:
            value, _ = decoder.raw_decode(source[start:])
        except json.JSONDecodeError as exc:
            last_error = exc
            continue
        selected, accepted = consider(value)
        if accepted:
            return selected
    try:
        value = json.loads(source)
    except json.JSONDecodeError as exc:
        last_error = exc
    else:
        selected, accepted = consider(value)
        if accepted:
            return selected
    if found:
        return first_value
    if last_error is not None:
        raise AIError(f"JSON decode error: {last_error.msg}") from last_error
    raise AIError("JSON decode error: empty response")


def _parse_summary_response(response: dict) -> str:
    text = _extract_content(response)
    if not text.strip():
        raise AIError("empty AI summary")
    try:
        parsed = _load_json(
            text, validator=lambda value: isinstance(value, dict) and "summary" in value
        )
    except AIError:
        if _looks_like_json(text):
            raise
        return text
    if isinstance(parsed, dict):
        summary = parsed.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            raise AIError("invalid summary JSON: missing key 'summary'")
        return summary
    return text


def _normalize_symbol_summary(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise AIError("invalid symbol summary: expected JSON object")
    role = value.get("role")
    summary = value.get("summary")
    if not isinstance(role, str) or not role.strip():
        if isinstance(summary, str) and summary.strip():
            role = summary.strip()
        else:
            raise AIError("missing key 'role'")
    else:
        role = role.strip()
    normalized: dict[str, object] = {"role": role}
    for key in ("calls", "risks"):
        item = value.get(key)
        if item is None:
            normalized[key] = []
            continue
        if isinstance(item, (str, dict)):
            item = [item]
        if not isinstance(item, list):
            raise AIError(f"invalid symbol summary: '{key}' must be a list")
        entries = []
        for entry in item:
            if isinstance(entry, str):
                entries.append(entry)
                continue
            if isinstance(entry, dict):
                text = next(
                    (
                        entry[field].strip()
                        for field in ("name", "symbol", "risk", "description")
                        if isinstance(entry.get(field), str) and entry[field].strip()
                    ),
                    None,
                )
                if text is not None:
                    entries.append(text)
                    continue
            raise AIError(
                f"invalid symbol summary: '{key}' must be a list of strings or named objects"
            )
        normalized[key] = entries
    return normalized


def _parse_symbol_summary_response(response: dict) -> dict[str, object]:
    return _normalize_symbol_summary(
        _load_json(
            _extract_content(response),
            validator=lambda value: isinstance(value, dict)
            and ("role" in value or "summary" in value),
        )
    )


def _parse_triage_response(response: dict, expected: set[str]) -> dict[str, str]:
    content = _extract_content(response)
    try:
        actions = _load_json(
            content, validator=lambda value: isinstance(value, dict) and set(value) == expected
        )
    except AIError as exc:
        raise AIError(f"invalid triage JSON: {exc}") from exc
    if not isinstance(actions, dict) or set(actions) != expected:
        raise AIError("triage paths do not match manifest")
    for path, action in actions.items():
        if not isinstance(path, str) or not isinstance(action, str) or action not in ALLOWED_TRIAGE_ACTIONS:
            raise AIError("invalid triage action")
    return actions


def triage_manifest(
    config: AIConfig,
    manifest: list[dict],
    focus: tuple[str, ...],
    cache_dir: Path,
    source_root: Path | None = None,
) -> dict[str, str]:
    compact = [
        {
            "path": item["path"],
            "est_tokens": item["est_tokens"],
            "est_tokens_original": item.get("est_tokens_original"),
        }
        for item in manifest
    ]
    prompt = {
        "manifest": compact,
        "focus": list(focus),
        "instructions": "Return only a JSON object mapping each path to full, outline, summary, or metadata.",
    }
    payload = {
        "model": config.model,
        "messages": [{"role": "user", "content": json.dumps(prompt, ensure_ascii=False)}],
        "temperature": 0,
        "stream": False,
    }
    cache_key = _cache_key(
        {"manifest": compact, "model": config.model, "focus": list(focus), "mode": "triage"}
    )
    expected = {item["path"] for item in compact}

    def validate(response: dict) -> bool:
        _parse_triage_response(response, expected)
        return True

    response = _request_json(config, payload, cache_key, cache_dir, validator=validate, source_root=source_root)
    return _parse_triage_response(response, expected)


def summarize_text(
    config: AIConfig,
    relative_path: str,
    content: str,
    cache_dir: Path,
    source_root: Path | None = None,
) -> str:
    if not content or not content.strip():
        raise AIError("empty summary input")
    prompt = {
        "path": relative_path,
        "content": content,
        "instructions": "Return a concise structured summary as nonempty text or a JSON object with a summary string.",
    }
    payload = {
        "model": config.model,
        "messages": [{"role": "user", "content": json.dumps(prompt, ensure_ascii=False)}],
        "temperature": 0,
        "stream": False,
    }
    cache_key = _cache_key(
        {"path": relative_path, "content": content, "model": config.model, "mode": "summary"}
    )
    def validate(response: dict) -> bool:
        _parse_summary_response(response)
        return True

    response = _request_json(config, payload, cache_key, cache_dir, validator=validate, source_root=source_root)
    return _parse_summary_response(response)
