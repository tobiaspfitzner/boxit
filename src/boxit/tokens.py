from __future__ import annotations

_EXACT_TOKEN_ERROR = (
    "Exact token counting requires tiktoken. "
    "Install with: uv tool install '.[exact]'"
)


def estimate_tokens(text: str) -> int:
    return (len(text) + 3) // 4


def count_exact_tokens(text: str, encoding: str = "o200k_base") -> int:
    try:
        import tiktoken
    except ImportError as exc:
        raise ValueError(_EXACT_TOKEN_ERROR) from exc

    enc = tiktoken.get_encoding(encoding)
    return len(enc.encode(text, disallowed_special=()))
