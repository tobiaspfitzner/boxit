# AGENTS.md

## Ziel
Lokales Python-CLI `boxit` (Release 0.6.0), das einen Projektordner mit gemischten Dateitypen in eine KI-lesbare UTF-8-`.txt`-Datei mit XML-Tags und Manifest packt. Lokale LLM-Zusammenfassungen sind optional über `--ai`/`--ai-summarize` und Symbol-Hybrid-Kompression über `--symbol-summarize` verfügbar.

## Tech Stack und Befehle
- Python mit `uv`; Laufzeit: Standardbibliothek, `pypdf`, `pathspec`, `openpyxl`, `python-docx`, `pyarrow`.
- Setup: `uv sync`
- Automatischer Export: `boxit` global oder `uv run boxit`; Input ist der aktuelle Ordner, Output `./boxit.txt`.
- Expliziter Export: `uv run boxit pack <quelle> -o <ziel.txt>`
- Projekt-Config: `.boxit/config.toml`
- Globale Installation: `uv tool install --reinstall .`
- Tests: `uv run python -m unittest discover -s tests -v`
- Syntaxcheck: `uv run python -m compileall -q src tests benchmarks`
- Token-Report: `boxit --report` (Top 5; automatisch über 50.000 verarbeitete Tokens, Warnung über 150.000)
- Code-Outline: `boxit --code-mode outline` oder `[pack] code_mode = "outline"`; Default `full`, CLI hat Vorrang.
- Budget/Fokus: `boxit --budget 120k --focus export,chart`; `k` bedeutet 1000 Tokens, Focus-Matching ist case-insensitive.
- Symbol-Hybrid: `boxit --symbol-summarize`; `[ai] symbol_min_tokens = 400`, `workers = 4`, `cache_dir = ".boxit/cache"`, `timeout = 30.0`.
- CI: `.github/workflows/ci.yml` für Pushs auf `main` und Pull Requests
- Release: `.github/workflows/release.yml` für Tags `v*.*.*`; Tag muss zur Version in `pyproject.toml` passen
- Kein separates Lint-Tool; der Syntaxcheck bleibt der minimale statische Check.

## Harte Constraints
- Standardmäßig ausschließlich lokal und offline; keine Uploads oder LLM-API-Calls ohne explizites `--ai`/`--ai-summarize`/`--symbol-summarize`-Opt-in. Opt-in erlaubt nur HTTP-Calls an den konfigurierten lokalen/compatiblen Endpoint via `urllib.request`.
- UTF-8, wohlgeformtes XML mit Root `<boxit version="2">`; alle Inhalts- und Attributwerte korrekt escapen.
- Manifest mit Pfad, Medientyp, Originalgröße, SHA-256, Aktion und Token-Schätzungen; Secrets werden nicht gelesen und erhalten keinen Hash.
- Secrets wie `.env` und typische Schlüsseldateien standardmäßig ausschließen und warnen.
- Keine Binärinhalte oder Base64-Payloads; Notebook-Outputs und Attachments entfernen.
- JSON/CSV/XLSX/Parquet-Modi `full`, `schema`, `schema+sample`; Standard `schema+sample` mit 100 Elementen. JSON/CSV fallen bei zu groß ausfallendem komprimiertem Output auf den Originaltext zurück. DOCX wird als Text extrahiert.
- Lockfiles, `*.min.js`, `*.min.css`, `*.map`, `vendor/`, `coverage/`, `.next/`, `.nuxt/`, `target/`, `.mypy_cache/`, `.ruff_cache/`, `.tox/`, `node_modules`, `dist`, `build`, `.pytest_cache` und bisherige generierte/VCS-Ordner standardmäßig `skipped`.
- TypeScript-Endungen `.ts`, `.tsx`, `.mts` und `.cts` verwenden `text/typescript`.
- Projekt-.gitignore über `pathspec`; `--no-gitignore` deaktiviert sie. `[pack] exclude = [...]` unterstützt zusätzliche relative Muster. Harte Secret-/Symlink-/Output-Regeln gewinnen immer.
- Symlinks nicht folgen; Zieldatei nicht rekursiv einlesen; hart excludeste Output-Pfade und `.boxit/config.toml` sind verboten.
- Nur vollständig valide frühere `boxit`-Exporte ersetzen; CR/CRLF-Inhalte bleiben beim XML-Parsen erhalten.
- Clean Break: `.bundle/config.toml` und `bundle.txt` bleiben unverändert und werden vom Scan ausgeschlossen.
- JSON-Array-Schema-Inference auf 100 Elemente begrenzen; bei Kürzung `schema_truncated=true`.
- Outline nur für Python und `.js`, `.mjs`, `.cjs`, `.ts`, `.tsx`, `.jsx`; `.mts`/`.cts` und andere Textdateien bleiben full. Der JS/TS-Lexer unterstützt Shebang, Kommentare, Strings, verschachtelte Templates, Regex-Literale, mehrzeilige Imports/Exports, exportierte Daten/Arrows und TS-Deklarationen. Top-Level-Laufzeitblöcke werden übersprungen; nur Lexer-/Klammerfehler, 0 Deklarationen oder nicht kürzere Outlines fallen auf den Originaltext zurück.
- Budget-Stufen dürfen fokussierte/Core-Dateien nicht downgraden; nicht erreichbares Budget erzeugt eine Warnung, Metadata-Downgrades verwenden `reason="budget limit"`.
- AI-Triage erwartet striktes Pfad→Aktion-JSON und fällt bei ungültiger Antwort/Timeout auf die deterministische Heuristik zurück. Overflow-Summaries verwenden `action="summarized"`; Secrets werden niemals gelesen oder an das Modell gesendet. Symbol-Hybrid ersetzt nur große nicht-fokussierte Python-/JS-TS-Bodies durch kompaktes JSON mit `role`, `calls`, `risks`; Imports, Exports, kleine und fokussierte Symbole bleiben Originalcode. Fehler/Übergröße fallen auf Outline-Stubs zurück; bei totalem Ausfall nach Möglichkeit auf kompakten Datei-Outline, fokussierte Symbole bleiben geschützt. Symbol-Cache-Keys sind `sha256` über das kompakte JSON-Array `[relative_path, symbol_name, body_sha256, model]`, Requests durch `workers` begrenzt. Der Symbol-Scanner fällt bei mehr als 100 verschachtelten JS/TS-Symbolen konservativ auf Fulltext zurück. Der konfigurierte `cache_dir` muss ein projekt lokales Unterverzeichnis sein (Root/absolute/`..` ungültig) und wird still vom Scan und als Output-Pfad ausgeschlossen.

## Git
- `auto-commit` für Arbeitsstände; Push nur nach ausdrücklicher Freigabe.
- Keine Secrets oder restricted Datasets committen.
- Repository: Git mit Remote `origin` auf `https://github.com/tobiaspfitzner/boxit.git`, Branch `main`.
- Tags und Pushes nur nach ausdrücklicher Freigabe; Releases enthalten Wheel und sdist.

## Aktiver Workflow
- `feature` für spätere Änderungen: minimaler Plan, Freigabe, Implementation, Tests und Review.
