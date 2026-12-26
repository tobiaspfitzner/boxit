# SPEC.md

Status: Release 0.6.0 implementiert, getestet und global als `boxit 0.6.0` installiert; Git-Repository mit Remote `origin` auf GitHub, Branch `main`.

## 1. Ziel und Nicht-Ziele

`boxit` packt einen lokalen Projektordner in eine universelle UTF-8-`.txt`-Datei mit wohlgeformtem XML, Manifest und lesbaren Dateiinhalten. Die Ausgabe ist für Gemini, Claude, ChatGPT, Mistral und Pi als Text lesbar.

Nicht Teil des MVP: Uploads und Base64-Binärpayloads. Lokale AI-Funktionen sind strikt opt-in über `--ai`/`--ai-summarize`/`--symbol-summarize` und verwenden nur den konfigurierten Endpoint.

## 2. CLI und Konfiguration

```text
boxit
boxit pack [<quelle>] [-o <ziel.txt>] [--data-mode full|schema|schema+sample] [--sample-size N] [--no-gitignore] [--report] [--code-mode full|outline] [--budget N] [--focus BEGRIFFE] [--ai] [--ai-summarize] [--symbol-summarize] [--ai-model MODEL] [--version]
```

- Ohne Argumente packt `boxit` den aktuellen Ordner und schreibt standardmäßig `./boxit.txt` dorthin. `--version` gibt die Paketversion aus.
- `boxit pack` akzeptiert dieselben Defaults. Explizite CLI-Optionen haben Vorrang vor der Projekt-Config.
- `--no-gitignore` deaktiviert nur die projektlocale `.gitignore`; harte Excludes bleiben aktiv.
- `--code-mode full|outline` steuert Source-Outlines; Default `full`, explizite CLI-Option hat Vorrang vor `[pack] code_mode`. Der JS/TS-Lexer unterstützt Shebang, Kommentare, Strings, verschachtelte Template-Literale mit `${...}`, Regex-Literale, mehrzeilige Imports/Exports, exportierte Daten-/Arrow-Deklarationen sowie TypeScript `interface`/`type`/`declare`. Top-Level-Laufzeitblöcke werden übersprungen, ohne erkannte Deklarationen zu verlieren. Nur echte Lexer-/Klammerfehler, 0 extrahierte Deklarationen oder nicht kürzere Outlines fallen auf den Originaltext zurück.
- `--budget` akzeptiert ganze Zahlen oder Strings mit optionalem `k`/`K` (Faktor 1000), z. B. `120k` oder `150000`; `0` ist ein expliziter Budgetwert. `--focus` nimmt komma-getrennte Begriffe oder Listen und matcht case-insensitive Teilstrings im relativen POSIX-Pfad. Explizite CLI-Werte haben Vorrang vor der Config.
- Budget-Stufen nach Determinismus: fokussierte und Core-Dateien bleiben full; Stufe 1: `test/`, `tests/`, `examples/`, `fixtures/` von full auf outline oder metadata, Stufe 2 übrige nicht-fokussierte Code-Dateien von full auf outline, Stufe 3 übrige nicht-fokussierte Nicht-Core-Dateien auf metadata mit `reason="budget limit"`, jeweils größte zuerst. Ist das Budget danach weiterhin nicht erreichbar, wird eine Warnung ausgegeben.
- Ohne Budget, aber mit Focus bleiben fokussierte und Core-Dateien full; nicht-fokussierte outline-fähige Code-Dateien werden auf outline gesetzt.
- `--ai` aktiviert Manifest-Triage nur zusammen mit `--focus` und/oder `--budget`; ohne diese Optionen und bei `--ai-model` allein wird kein Request ausgelöst, sondern eine Warnung ausgegeben. `--ai-summarize` aktiviert unabhängig Overflow-Summaries.
- `[ai]` konfiguriert `endpoint` (Default `http://127.0.0.1:11434/v1`), `model` (Default `llama3.2`), `summarize_over_tokens` (Default 12000), `cache` (Default true), `timeout` (Default 30.0; positive int/float, bool und <=0 sind ungültig), `symbol_min_tokens` (Default 400), `workers` (Default 4) und `cache_dir` (Default `.boxit/cache`; muss ein projekt lokales Unterverzeichnis sein, Root/absolute/`..`-Pfade sind ungültig). `BOXIT_AI_API_KEY` wird ausschließlich aus der Environment gelesen und nie in Config, Cache oder Output geschrieben.
- Triage erwartet ein JSON-Objekt `Pfade -> full|outline|summary|metadata` (tolerant gegenüber Code-Fences und kurzem Prosa); nur bekannte inhaltshaltige Pfade und erlaubte Aktionen sind gültig. Gültige Triage ersetzt die deterministische Budget-Heuristik; ungültige Antworten, unbekannte Pfade/Aktionen, Timeout oder Netzwerkfehler führen mit Warnung zum deterministischen Fallback.
- Overflow-Summaries verwenden strikt `est_tokens_original > summarize_over_tokens`; erfolgreich wird `action="summarized"` mit Reason `ai summary` und neuer `est_tokens` gesetzt, während `est_tokens_original` erhalten bleibt. Leere/ungültige Antworten, Timeout oder nicht kürzere Summaries fallen mit Warnung auf den deterministischen Content/Outline zurück.
- `--symbol-summarize` aktiviert hybrid symbol-level Kompression für Python sowie JS/TS. Imports, Exports, kleine Symbole und fokussierte Symbole bleiben Originalcode. Große nicht-fokussierte Symbol-Bodies werden durch kompaktes JSON mit `role`, `calls` und `risks` ersetzt (`"""@boxit-summary …"""` in Python, `/* @boxit-summary … */` in JS/TS). Ungültige Antworten, Timeouts oder nicht kürzere Summaries fallen mit konkretem Warngrund auf Outline-Stubs für betroffene Bodies zurück. Bei totalem Symbol-AI-Ausfall wird nach Möglichkeit auf einen kompakten deterministischen Datei-Outline zurückgefallen; fokussierte Symbole bleiben geschützt. Teilfehler behalten erfolgreiche Summaries und ersetzen nur die fehlgeschlagenen Bodies. JS-Marker escapen `/` als `\/`, damit Summary-Werte nicht aus dem Kommentar ausbrechen. Erfolg verwendet `action="summarized"` und Reason `symbol summary`. Der Symbol-Scanner fällt bei mehr als 100 verschachtelten JS/TS-Symbolen konservativ auf Fulltext zurück.
- Cache-Keys enthalten relativen Pfad, Content beziehungsweise kompaktes Manifest, Model, Mode und Fokus. Symbol-Keys verwenden `sha256` über das kompakte JSON-Array `[relative_path, symbol_name, body_sha256, model]`, damit Pfad-/Namensgrenzen nicht mehrdeutig werden. Nur validierte Antworten werden gecacht; Cache-Hits umgehen `urlopen`. Der konfigurierte Cache (`cache_dir`, Default `.boxit/cache`) wird still vom Scan und als Output-Pfad ausgeschlossen, auch mit `--no-gitignore`, damit erste und zweite Läufe identisch bleiben. Symbol-Requests sind durch `workers` begrenzt und deterministic in Originalreihenfolge gerendert.
- `--report` zeigt nach der Token-Zeile die Top 5 inhaltshaltiger Dateien nach `est_tokens`. Der Report erscheint auch automatisch bei strikt mehr als 50.000 verarbeiteten Gesamt-Tokens. Bei strikt mehr als 150.000 verarbeiteten Tokens wird eine Warnung über mögliche Kontextfenster-Überschreitung auf stderr ausgegeben.
- Projektspezifische Defaults stehen in `.boxit/config.toml`:

```toml
[pack]
output = "boxit.txt"
data_mode = "schema+sample"
code_mode = "full"
budget = "120k"
focus = ["export", "chart"]
sample_size = 100
overwrite = "previous" # oder "error"
exclude = ["temporary/", "*.log"]

[ai]
endpoint = "http://127.0.0.1:11434/v1"
model = "llama3.2"
summarize_over_tokens = 12000
cache = true
symbol_min_tokens = 400
workers = 4
cache_dir = ".boxit/cache"
```

- `output` muss relativ zum Projektordner bleiben und dort bleiben.
- `overwrite = "previous"` ersetzt nur ein erkanntes früheres `boxit`-Export; `"error"` bricht bei Konflikt ab.
- `exclude` verwendet relative Gitwildmatch-Muster. Globale Gitignore-Regeln werden nicht gelesen.
- Clean Break: `.bundle/config.toml` und `bundle.txt` werden nicht als Config/Output verwendet, bleiben unverändert und werden vom Scan ausgeschlossen.
- Globale Installation: `uv tool install --reinstall .`. Ruby Bundler `/usr/bin/bundle` bleibt unverändert.

## 3. Ausgabeformat

Schematisches Beispiel (verkürzt):

```xml
<boxit version="2">
  <manifest>
    <entry path="hello.py" media_type="text/x-python" size="12" sha256="…" action="included" est_tokens="4" est_tokens_original="4"/>
  </manifest>
  <files>
    <file path="hello.py" action="included">
      <content>print(&quot;hi&quot;)</content>
    </file>
  </files>
</boxit>
```

- Nach jedem `<entry>` im `<manifest>` steht ein Zeilenumbruch; `<content>`-Blöcke werden nicht umformatiert.
- `<manifest>` enthält pro Datei `path`, `media_type`, `size`, `sha256`, `action`, optional `reason`, `est_tokens` und `est_tokens_original`. Erfolgreiche Source-Outlines verwenden `action="outline"` und einen deterministic reason; Symbol-Summaries verwenden `action="summarized"` mit Reason `symbol summary`, Symbol-Fallbacks `action="outline"` mit Reason `symbol outline fallback`; sonstige Fallbacks verwenden `action="included"`.
- `est_tokens` schätzt den finalen verarbeiteten Content; `est_tokens_original` schätzt den Originalinhalt. Beide verwenden grob `Zeichen / 4`, aufgerundet.
- Für Textdateien zählen Originalzeichen; für Binärdateien dient die Originalbytegröße als grobe Proxy-Schätzung. Secrets und übersprungene Dateien haben keinen Originalwert.
- `<file>`-Elemente enthalten `<content>`, `<metadata>` für Binärdateien oder einen gekennzeichneten `<placeholder>` für Ausschlüsse und Fehler. Budget-Downgrades zu metadata verwenden `reason="budget limit"`.
- Der Terminal-Output am Ende zeigt die Summen für verarbeitete und originale Tokens.

## 4. Dateitypen und Verarbeitung

| Typ | v0.6.0-Verhalten |
|---|---|
| Code und Text | Volltext aufnehmen, XML-escapen. TypeScript (`.ts`, `.tsx`, `.mts`, `.cts`) verwendet `text/typescript`. Unter `code_mode=outline` werden Python via `ast` und JS/TS via deterministischem Lexer/Scanner für `.js`, `.mjs`, `.cjs`, `.ts`, `.tsx`, `.jsx` gekürzt; nur Lexer-/Klammerfehler, keine Deklarationen oder nicht kürzere Outlines fallen auf den Originaltext zurück. Gültige Top-Level-Laufzeitblöcke werden übersprungen. `.mts`/`.cts` und andere generische Textdateien bleiben full. |
| JSON | Schema/Struktur und je nach Modus vollständige Daten, nur Schema oder deterministische Stichprobe. Ist der komprimierte Output >= Originaltext, erfolgt ein Full-Text-Fallback mit `action="included"`. |
| CSV | Header, Spaltentypen und Zeilenanzahl; dieselben drei Datenmodi und derselbe Full-Text-Fallback wie bei JSON. |
| Jupyter (`.ipynb`) | Zellquellen und sinnvolle Metadaten erhalten; `outputs`, `execution_count` und `attachments` entfernen. |
| PDF | Text mit `pypdf`; bei Fehlern Warnung und gekennzeichneter Platzhalter. |
| XLSX (`.xlsx`) | Sheets mit `openpyxl`; je Sheet Schema, Stichprobe oder vollständige Tabellenzeilen nach `data_mode`. |
| Parquet (`.parquet`) | Arrow-Schema plus Schema/Sample/Full mit `pyarrow`; Binärwerte werden nicht roh ausgegeben. |
| DOCX (`.docx`) | Absätze und Tabellen mit `python-docx` als Text extrahieren. |
| Binärdateien/unbekannte Formate | Nur Pfad, Medientyp, Originalgröße und SHA-256 als Metadaten/Platzhalter. |
| Secrets | Standardmäßig ausschließen, warnen und ohne Lesen/Hash im Manifest protokollieren. |

Parserfehler neuer Formate werden wie PDF-Fehler als Warnung und `<placeholder>` behandelt.

## 5. Excludes und Robustheit

- Standard-`skipped`: `uv.lock`, `package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`, `Cargo.lock`, `*.min.js`, `*.min.css`, `*.map`, `vendor/`, `coverage/`, `.next/`, `.nuxt/`, `target/`, `.mypy_cache/`, `.ruff_cache/`, `.tox/`, `node_modules`, `dist`, `build`, `.pytest_cache`, `.git`, `.venv`, `__pycache__`, `.DS_Store` und die Legacy-Pfade `.bundle`/`bundle.txt`.
- Projekt-.gitignore wird mit `pathspec` ausgewertet, einschließlich Negation. `--no-gitignore` schaltet nur diesen Layer ab.
- Config-`exclude`-Muster werden zusätzlich angewendet. Secrets, Symlinks und die Zieldatei haben immer Vorrang.
- `_array_item_schema()` untersucht maximal 100 Array-Elemente rekursiv. Größere Arrays setzen `schema_truncated=true` und `items_inspected`; deterministische `one_of`-Varianten bleiben erhalten.
- Symlinks werden nicht gefolgt; die Zieldatei wird nicht rekursiv eingelesen; fremde vorhandene Zieldateien werden nicht überschrieben.
- Hart excludeste Output-Pfade, Legacy-`bundle.txt` und `.boxit/config.toml` werden als Ziel abgelehnt.
- Vorherige Exporte werden vollständig als wohlgeformtes `<boxit version="2">`-Dokument mit `manifest` und `files` validiert.
- CR und CRLF werden als XML-Zeichenreferenzen serialisiert, damit geparste Contents unverändert bleiben; BOM-fähige `.gitignore`-Dateien werden unterstützt.
- Der MVP hält XML und JSON-Schemata im Arbeitsspeicher; für sehr große Inputs ist Streaming später nötig. Secret-Erkennung ist dateinamenbasiert.
- Die SVG-Größenregel und eine OCR-/Textbeschreibung sind für Issue 1 nicht implementiert; das bisherige SVG-Metadaten-Verhalten bleibt unverändert und wird separat besprochen.

## 6. Akzeptanzkriterien

1. Ein gemischter Testordner erzeugt eine per XML-Parser lesbare `<boxit version="2">`-Datei mit Manifest.
2. Rename, `.boxit/config.toml`, `boxit.txt` und Clean-Break-Legacy-Verhalten sind getestet.
3. Harte Excludes, Projekt-.gitignore, Negation, Config-Excludes und `--no-gitignore` sind nachweisbar.
4. JSON/CSV/XLSX/Parquet-Verhalten ist für die Datenmodi nachweisbar; DOCX liefert Text.
5. Notebooks enthalten keine Outputs, Execution Counts oder Base64-Attachments; Binärpayloads werden nicht ausgegeben.
6. Manifest enthält Zeilenumbrüche nach Einträgen sowie `est_tokens`/`est_tokens_original`; Terminal zeigt Gesamtsummen.
7. Große JSON-Arrays werden auf 100 rekursiv untersuchte Elemente begrenzt und als gekürzt markiert.
8. `uv run python -m unittest discover -s tests -v` und der Syntaxcheck sind erfolgreich.
9. Kleine JSON/CSV-Fallbacks, Minified-/Vendor-Excludes und TypeScript-MIME-Typen sind durch Regressionstests abgedeckt.
10. Token-Report, 50k-/150k-Schwellen, Warnung, neue Cache-/Build-Excludes und `*.map` sind durch Regressionstests abgedeckt.
11. Python-/JS-TS-Outlines, Config-/CLI-Override, Parse-Fallback und unveränderte JSON/CSV-Verhalten sind durch Regressionstests abgedeckt.
12. Budget-Compliance, Fokuspriorität, k-Suffix-Parsing, unerreichbares Mini-Budget und Focus ohne Budget sind durch Regressionstests abgedeckt.
13. Opt-in-AI, Triage, Summaries, Cache-Hit/Disabled/Korrupt, Timeouts, Secret-Garantie und Cache-Exclude sind offline mit Mocks abgedeckt.
14. Symbol-Hybrid-Rendering für Python und JS/TS, Schwellen, Fokus-Erhalt, Cache-Hit, begrenzte Parallelität, Fallbacks, BOM/Non-ASCII und Opt-in ohne Network sind durch Regressionstests abgedeckt.

## 7. CI und Release

- `.github/workflows/ci.yml` läuft bei Pushs auf `main` und Pull Requests: uv-Sync mit Lockfile, Syntaxcheck, vollständige Tests und `uv build`.
- `.github/workflows/release.yml` läuft bei Tags `v*.*.*`: Der Tag muss zur Version in `pyproject.toml` passen; Tests und Build wiederholen sich vor dem Release.
- Das Release-Job hat nur `contents: write` und verwendet `GITHUB_TOKEN`; es erstellt das GitHub-Release mit Wheel, sdist und generierten Notes.
- Tags und Pushes erfolgen nur nach ausdrücklicher Freigabe; kein Force-Push und kein Überschreiben bestehender Tags.

## 8. Roadmap

Das optionale lokale AI-Add-on ist über `--ai`/`--ai-summarize` sowie `--symbol-summarize` verfügbar; ohne diese Flags bleibt `boxit` offline.
