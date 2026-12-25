from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

TABLE_DATA_MODES = frozenset({"full", "schema", "schema+sample"})


def json_default(value: object) -> str:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "<binary>"
    return str(value)


def value_type(value: object) -> str:
    if value is None:
        return "empty"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "binary"
    text = str(value).strip()
    if not text:
        return "empty"
    if text.lower() in {"false", "true"}:
        return "boolean"
    if re.fullmatch(r"[+-]?\d+", text):
        return "integer"
    try:
        float(text)
    except ValueError:
        return "string"
    return "number"


def combine_types(types: set[str]) -> str:
    types = set(types)
    types.discard("empty")
    if not types:
        return "string"
    if types == {"integer"}:
        return "integer"
    if types <= {"integer", "number"}:
        return "number"
    if types == {"boolean"}:
        return "boolean"
    if types == {"binary"}:
        return "binary"
    return "string"


def table_action(data_mode: str) -> str:
    return {"full": "included", "schema": "schema", "schema+sample": "sampled"}[data_mode]


def table_reason(source: str, data_mode: str, sample_size: int) -> str | None:
    if data_mode == "full":
        return None
    if data_mode == "schema":
        return f"{source} schema"
    return f"{source} schema+sample (sample_size={sample_size})"


def table_payload(
    header: Sequence[object],
    rows: Iterable[Sequence[object]],
    data_mode: str,
    sample_size: int,
) -> dict[str, object]:
    if data_mode not in TABLE_DATA_MODES:
        raise ValueError(f"unknown table data mode: {data_mode}")
    if sample_size < 0:
        raise ValueError("sample_size must be greater than or equal to 0")

    columns = [
        str(name) if name not in (None, "") else f"column_{index + 1}"
        for index, name in enumerate(header)
    ]
    if data_mode == "full":
        full_rows: list[list[object]] = []
        for row in rows:
            values = list(row)
            if not values:
                continue
            while len(columns) < len(values):
                columns.append(f"column_{len(columns) + 1}")
            full_rows.append(values)
        return {"columns": columns, "rows": full_rows, "row_count": len(full_rows)}

    column_types: list[set[str]] = [set() for _ in columns]
    sample_rows: list[list[object]] = []
    row_count = 0
    for row in rows:
        values = list(row)
        if not values:
            continue
        while len(columns) < len(values):
            columns.append(f"column_{len(columns) + 1}")
            column_types.append(set())
        row_count += 1
        if data_mode == "schema+sample" and len(sample_rows) < sample_size:
            sample_rows.append(values)
        for index, value in enumerate(values):
            column_types[index].add(value_type(value))

    schema = {
        "columns": [
            {"name": name, "type": combine_types(column_types[index])}
            for index, name in enumerate(columns)
        ],
        "row_count": row_count,
    }
    if data_mode == "schema":
        return {"schema": schema}
    return {
        "schema": schema,
        "sample": {"columns": columns, "rows": sample_rows},
        "sampled_rows": len(sample_rows),
        "total_rows": row_count,
    }
