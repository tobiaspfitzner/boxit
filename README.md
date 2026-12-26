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
- Deterministic local processing by default; AI features only with explicit opt-in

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

To print the installed version:

```bash
boxit --version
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

## Optional local AI add-on (opt-in)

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

Imports, exports, small symbols, and focused symbols retain their original code. Large symbol bodies are replaced by compact JSON markers containing `role`, `calls`, and `risks`; failed or invalid responses use deterministic outline stubs, with a compact file-outline fallback for total AI failure when focus allows it. Symbol summaries use the same opt-in AI endpoint and cache as the other AI features. The symbol scanner is conservative and falls back to full text beyond 100 nested JS/TS symbols.

`--ai` requires `--focus` and/or `--budget`; without them no request is made. `--ai-model` alone also makes no request. Configuration lives in `[ai]`:

```toml
[ai]
endpoint = "http://127.0.0.1:11434/v1"
model = "llama3.2"
timeout = 30.0
summarize_over_tokens = 12000
cache = true
symbol_min_tokens = 400
workers = 4
cache_dir = ".boxit/cache"
```

`timeout` accepts positive integer or float values; booleans and non-positive values are rejected. Triage expects a strict JSON object mapping paths to `full`, `outline`, `summary`, or `metadata`. Invalid responses and timeouts fall back to the deterministic heuristic with a warning. Overflow summaries use `action="summarized"` and preserve the original token estimate. The API key is read only from `BOXIT_AI_API_KEY`; the configured cache directory (`.boxit/cache` by default) must be a project subdirectory, is excluded from packing, and is rejected as an output path.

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

## Benchmarks

The deterministic, fully local core (`outline`, `budget`, and `focus`) is the recommended standard for large projects and needs no LLM preprocessing. `--symbol-summarize`, `--ai-summarize`, and `--ai` are optional opt-in add-ons.

`benchmarks/bench.py` provides reproducible pack and optional QA measurements. The reference run uses showkit with **799,703 raw estimated tokens** and **59 JS/TS files**. Pack times are rounded reference values, and deterministic token metrics were reproduced with the benchmark. QA scores are from a 10-question judge evaluation using `mistral-small-latest` with a 256k context.

| Mode | Pack Time | Est. Tokens | Token Savings | Code Fallback | QA Score | Efficiency (Score / 100k tok) |
|---|---:|---:|---:|---:|---:|---:|
| `full` (baseline) | ~62 ms | 799,703 | 0.0% | 0% | — *(exceeds 256k ctx)* | — |
| `outline` (`--code-mode outline`) | ~1.44 s | 53,961 | **93.3%** | **0%** | 0.67 | **1.24** |
| `budget-120k` (`--budget 120k --focus export,chart`) | ~1.27 s | 119,443 | **85.1%** | **0%** | 0.68 | 0.57 |
| `focus-outline` (`--focus export,chart`) | ~1.26 s | 144,079 | **82.0%** | **0%** | **0.77** | 0.53 |

Key takeaways:

- **0% outline fallbacks** across all 59 JS/TS files at approximately 1.3 seconds of deterministic pack time.
- **`outline`** reduces bundle size by **93.3%** (800k → 54k tokens) with the highest information density (**1.24**).
- **`focus-outline`** keeps focus files in full text and outlines the rest, reaching a **0.77 QA score** at **82.0% token savings**, completely offline without LLM preprocessing.

Reproduce the deterministic showkit measurements with:

```bash
uv run python benchmarks/bench.py run /path/to/showkit \
  --modes full,outline,budget-120k,focus-outline \
  --focus export,chart \
  --save .bench/showkit.json --report-md .bench/showkit.md
```

For the optional 10-question QA evaluation, provide a local QA JSON list and use an explicit opt-in endpoint/model:

```bash
uv run python benchmarks/bench.py run /path/to/showkit \
  --modes outline,budget-120k,focus-outline \
  --focus export,chart --qa .bench/showkit-qa.json \
  --model mistral-small-latest --endpoint https://api.mistral.ai/v1 \
  --max-context-tokens 256000 --judge \
  --report-md .bench/showkit-qa.md
```

`--model` is required with `--qa`; `--timeout` defaults to 30.0 seconds and is used for QA, judge, and symbol-summary requests. The API key is read only from `BOXIT_AI_API_KEY`. QA scores use case-insensitive `must_mention` matches, with an optional separate 0/1/2 judge score. Modes above the context limit are marked `context_exceeded`. Local QA sets, snapshots, and reports belong under `.bench/`, which is gitignored.

For a fast offline regression check, the five-file synthetic fixture and snapshot comparison are also available:

```bash
uv run python benchmarks/bench.py run benchmarks/fixture_mini \
  --modes full,outline,budget-120k,focus-outline \
  --save .bench/run.json --report-md .bench/report.md
uv run python benchmarks/bench.py compare .bench/before.json .bench/after.json
```

The default modes are `full,outline`; additional modes are comma-separated. Deterministic benchmarks are fully offline. `symbol-summarize` without `--qa` is reported as `ai_opt_in_required` and makes no request. Optional QA evaluation is strictly opt-in.

## License

MIT License, see [LICENSE](LICENSE).
