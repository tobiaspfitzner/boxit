# boxit

Local Python CLI that packs a project folder with code, data, notebooks, PDFs, and other file types into one AI-readable UTF-8 `.txt` file with XML tags and a manifest.

## Features

- XML export with manifest, SHA-256, and token estimates
- JSON, CSV, XLSX, and Parquet with `full`, `schema`, and `schema+sample` modes
- Notebooks without outputs and base64 attachments
- PDF and DOCX text extraction
- Smart excludes for secrets, lockfiles, minified/vendor files, source maps, and build/cache folders, plus project-local `.gitignore`
- Optional top-five token report and large-bundle context-window warnings
- Deterministic Python and JS/TS code outlines with `--code-mode outline`
- Deterministic token budgets and case-insensitive focus priorities
- Optional local AI triage, overflow summaries, and symbol-level hybrid compression with SHA-256 caching
- Entirely local processing; no uploads or LLM API calls

## Installation

### From GitHub — no clone needed

```bash
uv tool install git+https://github.com/tobiaspfitzner/boxit
```

### From a local checkout

```bash
uv tool install .
```

For an update:

```bash
uv tool install --reinstall .
```

For local development without a global install:

```bash
uv sync
uv run boxit
```

## Usage

Run from the project folder you want to pack:

```bash
boxit
```

The input is the current folder and the output is `./boxit.txt`.

Explicit export:

```bash
boxit pack <source> -o <target.txt>
```

For a deterministic code outline:

```bash
boxit --code-mode outline
```

The default is `full`. The CLI option overrides `.boxit/config.toml`. The JS/TS lexer handles shebangs, comments, strings, nested template literals, regex literals, multiline imports/exports, exported data and arrow functions, and TypeScript interfaces/types/declare statements. Top-level runtime statements are skipped without discarding recognized declarations. Only lexer/bracket errors, zero extracted declarations, or outlines that are not shorter fall back to the original text.

For a top-five token report:

```bash
boxit --report
```

The report is also shown automatically above 50,000 processed tokens. Above 150,000 processed tokens, a context-window warning is printed.

For a budgeted export with focus priorities:

```bash
boxit --budget 120k --focus export,chart
```

`k` means 1000 tokens. Without `--budget`, `--focus` keeps focused and core files full and outlines other code files. Budget stages downgrade test/example and other code files to outlines, then non-core files to metadata. If the budget cannot be met, a warning is printed.

## Local AI add-on (opt-in)

For AI manifest triage with focus and/or budget:

```bash
boxit --ai --focus export --budget 120k
```

For large-file overflow summaries:

```bash
boxit --ai-summarize
```

For symbol-level hybrid compression of large, non-focused Python and JS/TS symbols:

```bash
boxit --symbol-summarize --focus export
```

Imports, exports, small symbols, and focused symbols retain their original code. Large symbol bodies are replaced by compact JSON markers containing `role`, `calls`, and `risks`; failures fall back to a signature-only outline when it is shorter. Symbol summaries use the same opt-in AI endpoint and cache as the other AI features. The symbol scanner is conservative and falls back to full text beyond 100 nested JS/TS symbols.

`--ai` requires `--focus` and/or `--budget`; without them no request is made. `--ai-model` alone also makes no request. Configuration lives in `[ai]`:

```toml
[ai]
endpoint = "http://127.0.0.1:11434/v1"
model = "llama3.2"
summarize_over_tokens = 12000
cache = true
symbol_min_tokens = 400
workers = 4
cache_dir = ".boxit/cache"
```

Triage expects a strict JSON object mapping paths to `full`, `outline`, `summary`, or `metadata`. Invalid responses and timeouts fall back to the deterministic heuristic with a warning. Overflow summaries use `action="summarized"` and preserve the original token estimate. The API key is read only from `BOXIT_AI_API_KEY`; the configured cache directory (`.boxit/cache` by default) must be a project subdirectory, is excluded from packing, and is rejected as an output path.

Project-specific defaults live in `.boxit/config.toml`:

```toml
[pack]
output = "boxit.txt"
data_mode = "schema+sample"
code_mode = "full"
budget = "120k"
focus = ["export", "chart"]
sample_size = 100
overwrite = "previous"
exclude = ["temporary/", "*.log"]
```

`--no-gitignore` disables the project-local `.gitignore`; hard excludes remain active.

## Example output

Formatted for readability; the actual export is UTF-8 XML:

```xml
<?xml version='1.0' encoding='utf-8'?>
<boxit version="2">
  <manifest>
    <entry path="hello.py" action="included" media_type="text/x-python"
           size="21" sha256="dedeed76e371ab1cb0454d9814de0ec8c0dab847af727fd3078ccc91bc396120"
           est_tokens="6" est_tokens_original="6" />
  </manifest>
  <files>
    <file path="hello.py" action="included">
      <content>print("Hello boxit")</content>
    </file>
  </files>
</boxit>
```

## Development

```bash
uv sync
uv run python -m unittest discover -s tests -v
uv run python -m compileall -q src tests benchmarks
```

### Benchmarking

The standalone benchmark uses only the Python standard library and the existing `boxit` API. Its five-file synthetic fixture supports fast offline regression checks:

```bash
uv run python benchmarks/bench.py run benchmarks/fixture_mini \
  --modes full,outline,budget-120k,focus-outline \
  --save .bench/run.json --report-md .bench/report.md
uv run python benchmarks/bench.py compare .bench/before.json .bench/after.json
```

The default modes are `full,outline`; additional modes are comma-separated. Ebene A is fully offline. `symbol-summarize` without `--qa` is reported as `ai_opt_in_required` and makes no request. Optional Ebene-B QA is strictly opt-in:

```bash
uv run python benchmarks/bench.py run <target_dir> --modes full,outline \
  --qa .bench/qa.json --model llama3.2 --endpoint http://127.0.0.1:11434/v1 \
  --max-context-tokens 128000 --judge --report-md .bench/qa-report.md
```

`--model` is required with `--qa`; the API key is read only from `BOXIT_AI_API_KEY`. QA scores are based on case-insensitive `must_mention` matches, with an optional separate 0/1/2 judge score. Overall values are means across evaluated modes. Modes above the context limit are marked `context_exceeded`. Local QA sets, snapshots, and reports belong under `.bench/`, which is gitignored.

## License

MIT License, see [LICENSE](LICENSE).
