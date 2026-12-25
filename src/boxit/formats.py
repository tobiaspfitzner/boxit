from __future__ import annotations

import json
from pathlib import Path

from .tables import json_default, table_action, table_payload, table_reason


def xlsx_content(
    path: Path, data_mode: str, sample_size: int
) -> tuple[str, str, str | None, int | None]:
    try:
        from openpyxl import load_workbook

        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            sheets = []
            for sheet in workbook.worksheets:
                rows = sheet.iter_rows(values_only=True)
                header = list(next(rows, ()))
                payload = table_payload(header, rows, data_mode, sample_size)
                sheets.append({"name": sheet.title, "data": payload})
            content = json.dumps(
                {"sheets": sheets}, ensure_ascii=False, default=json_default
            )
            return (
                table_action(data_mode),
                content,
                table_reason("XLSX", data_mode, sample_size),
                None,
            )
        finally:
            workbook.close()
    except Exception as exc:
        raise ValueError(f"XLSX extraction failed ({type(exc).__name__})") from exc


def docx_content(path: Path) -> tuple[str, str, str | None, int | None]:
    try:
        from docx import Document

        document = Document(str(path))
        parts = [paragraph.text for paragraph in document.paragraphs if paragraph.text]
        for table in document.tables:
            for row in table.rows:
                parts.append("\t".join(cell.text for cell in row.cells))
        text = "\n".join(parts)
    except Exception as exc:
        raise ValueError(f"DOCX extraction failed ({type(exc).__name__})") from exc
    if not text.strip():
        raise ValueError("DOCX contains no extractable text")
    return "included", text, None, None


def parquet_content(
    path: Path, data_mode: str, sample_size: int
) -> tuple[str, str, str | None, int | None]:
    try:
        import pyarrow.parquet as pq

        parquet_file = pq.ParquetFile(str(path))
        try:
            names = parquet_file.schema_arrow.names

            def rows():
                for batch in parquet_file.iter_batches(batch_size=1024):
                    for row in batch.to_pylist():
                        yield [row.get(name) for name in names]

            payload = table_payload(names, rows(), data_mode, sample_size)
            payload["arrow_schema"] = str(parquet_file.schema_arrow)
            content = json.dumps(payload, ensure_ascii=False, default=json_default)
            return (
                table_action(data_mode),
                content,
                table_reason("Parquet", data_mode, sample_size),
                None,
            )
        finally:
            parquet_file.close()
    except Exception as exc:
        raise ValueError(f"Parquet extraction failed ({type(exc).__name__})") from exc
