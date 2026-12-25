# boxit

Lokales Python-CLI, das einen Projektordner mit Code, Daten, Notebooks, PDFs und weiteren Dateitypen in eine KI-lesbare UTF-8-`.txt`-Datei mit XML-Tags und Manifest packt.

## Features

- XML-Export mit Manifest, SHA-256 und Token-Schätzung
- JSON, CSV, XLSX und Parquet mit `full`, `schema` und `schema+sample`
- Notebooks ohne Outputs und Base64-Attachments
- PDF-Text sowie DOCX-Text-Extraktion
- Smarte Excludes für Secrets, Lockfiles, Build-/Cache-Ordner und projektlokale `.gitignore`
- Ausschließlich lokale Verarbeitung; keine Uploads oder LLM-API-Calls

## Installation

```bash
uv tool install .
```

Für ein Update:

```bash
uv tool install --reinstall .
```

Alternativ lokal ohne globale Installation:

```bash
uv sync
uv run boxit
```

## Verwendung

Im aktuellen Projektordner:

```bash
boxit
```

Input ist der aktuelle Ordner, Output ist `./boxit.txt`.

Expliziter Export:

```bash
boxit pack <quelle> -o <ziel.txt>
```

Projektspezifische Defaults liegen in `.boxit/config.toml`:

```toml
[pack]
output = "boxit.txt"
data_mode = "schema+sample"
sample_size = 100
overwrite = "previous"
exclude = ["temporary/", "*.log"]
```

`--no-gitignore` deaktiviert die projektlocale `.gitignore`; harte Excludes bleiben aktiv.

## Entwicklung

```bash
uv sync
uv run python -m unittest discover -s tests -v
uv run python -m compileall -q src tests
```

## Lizenz

MIT License, siehe [LICENSE](LICENSE).
