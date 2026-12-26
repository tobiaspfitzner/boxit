# boxit

Local Python CLI that packs a project folder with code, data, notebooks, PDFs, and other file types into one AI-readable UTF-8 `.txt` file with XML tags and a manifest.

## Features

- XML export with manifest, SHA-256, and token estimates
- JSON, CSV, XLSX, and Parquet with `full`, `schema`, and `schema+sample` modes
- Notebooks without outputs and base64 attachments
- PDF and DOCX text extraction
- Smart excludes for secrets, lockfiles, minified/vendor files, source maps, and build/cache folders, plus project-local `.gitignore`
- Optional top-five token report and large-bundle context-window warnings
- Deterministic code outlines across 9 languages (Python, JavaScript, TypeScript, C, C++, CUDA, Rust, Java, C#) via a unified offline `tree-sitter` engine (`boxit compact`)
- Deterministic token budgets and case-insensitive focus priorities
- Optional local AI triage, overflow summaries, and symbol-level hybrid compression across all 9 languages with SHA-256 caching
- Deterministic local processing by default; AI features only with explicit opt-in

## Supported Languages

`boxit` uses official, 100% offline `tree-sitter` grammar packages on PyPI—no runtime downloads, no network access:

| Language | Extra | File extensions |
|---|---|---|
| Python | `python` | `.py` |
| JavaScript | `js` | `.js`, `.mjs`, `.cjs`, `.jsx` |
| TypeScript | `ts` | `.ts`, `.tsx`, `.mts`, `.cts` |
| C | `c` | `.c`, `.h` |
| C++ | `cpp` | `.cpp`, `.cc`, `.cxx`, `.hpp`, `.hh` |
| CUDA | `cuda` | `.cu`, `.cuh` |
| Rust | `rust` | `.rs` |
| Java | `java` | `.java` |
| C# | `csharp` | `.cs` |

If a grammar package for a language is not installed, `boxit` never crashes: it deterministically falls back to full text for that file and prints a single install hint per missing language.

## Installation

### Recommended (all 9 languages + `--exact` token counting)

```bash
uv tool install '.[all]'
```

Or directly from GitHub:

```bash
uv tool install 'boxit[all] @ git+https://github.com/tobiaspfitzner/boxit'
```

### Modular installation (pick only what you need)

Install only the language grammars you use, all 9 grammars without `tiktoken` (`langs`), or core-only:

```bash
uv tool install '.[cpp,cuda,rust]'
uv tool install '.[python,ts]'
uv tool install '.[langs]'
uv tool install .
```

Optional extras:

- `python`, `js`, `ts`, `c`, `cpp`, `cuda`, `rust`, `java`, `csharp` — individual language grammars
- `langs` — all 9 language grammars
- `exact` — `tiktoken` for `boxit calc --exact`
- `all` — `langs` + `exact`

For an update:

```bash
uv tool install --reinstall '.[all]'
```

For local development without a global install:

```bash
uv sync --extra all
uv run boxit
```

## Usage

Pack the current folder, or a selected directory, into `boxit.txt` in that folder (unless `output` is set in `.boxit/config.toml`):

```bash
boxit
boxit [dir]
```

Use `-o/--output` to choose another file. `-c/--copy` copies the generated bundle to the clipboard, and `-v/--verbose` lists ignored/generated paths and warnings:

```bash
boxit [dir] -o <target.txt> -c -v
```

`boxit --version` prints the installed version and active tree-sitter languages (for example `boxit 0.8.0 (languages: c, cpp, csharp, cuda, java, js, python, rust, ts)`). `--report` shows the five files with the highest estimated token counts; large bundles also trigger automatic reports and context-window warnings.

### Compact exports

`boxit compact` uses deterministic code outlines and accepts an optional directory and token budget. Use `-f` for comma-separated, case-insensitive path priorities and `--ai` to enable the configured AI strategy:

```bash
boxit compact [50k] [-f ...] [--ai]
boxit compact 50k -f export,chart --ai
```

`k` means 1000 tokens. Without `--ai`, compact exports are deterministic and make no AI requests. Budget stages downgrade test/example and other code files to outlines, then non-core files to metadata; a warning is printed if the budget cannot be met.

### Token counts

```bash
boxit calc [dir]
boxit calc --exact
```

`calc` compares full and compact token counts without writing a bundle. Estimated counts are the default; `--exact` uses `tiktoken` and requires the optional extra described above.

### Read one file or symbol

```bash
boxit read <path> [symbol]
boxit read src/example.py my_function
```

Use `--root <dir>` when the project root is not the current folder.

## Optional local AI (opt-in)

In the CLI, AI runs only when `boxit compact --ai` is explicitly used. The strategy is selected by `[ai] strategy` in `.boxit/config.toml`:

- `symbol` (default): compact large symbol bodies across all supported languages.
- `triage`: choose `full`, `outline`, `summary`, or `metadata` for each manifest path.
- `summary`: summarize files whose original token estimate exceeds `summarize_over_tokens`.

For example:

```bash
boxit compact 120k -f export,chart --ai
```

For `symbol`, imports, exports, small symbols, and focused symbols retain their original code. Large symbol bodies are replaced by compact JSON markers containing `role`, `calls`, and `risks`; failed or invalid responses use deterministic outline stubs, with a compact file-outline fallback for total AI failure when focus allows it. Symbol summaries use the same opt-in AI endpoint and cache as the other AI features. The symbol scanner is conservative and falls back to full text beyond 100 nested symbols.

The `triage` strategy requires a focus and/or a compact budget; without them it is skipped with a warning. Configuration lives in `[ai]`:

```toml
[ai]
endpoint = "http://127.0.0.1:11434/v1"
model = "llama3.2"
strategy = "symbol"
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

The deterministic, fully local core (`boxit` and `boxit compact`) is the recommended standard for large projects and needs no LLM preprocessing. The `symbol`, `triage`, and `summary` AI strategies are optional opt-in add-ons used with `boxit compact --ai`.

`benchmarks/bench.py` provides reproducible pack and optional QA measurements. The reference run uses showkit with **799,703 raw estimated tokens** and **59 JS/TS files**. Pack times are rounded reference values, and deterministic token metrics were reproduced with the benchmark. QA scores are from a 10-question judge evaluation using `mistral-small-latest` with a 256k context.

| Mode | Pack Time | Est. Tokens | Token Savings | Code Fallback | QA Score | Efficiency (Score / 100k tok) |
|---|---:|---:|---:|---:|---:|---:|
| `full` (baseline) | ~62 ms | 799,703 | 0.0% | 0% | — *(exceeds 256k ctx)* | — |
| `outline` (`boxit compact`) | ~1.44 s | 53,961 | **93.3%** | **0%** | 0.67 | **1.24** |
| `budget-120k` (`boxit compact 120k -f export,chart`) | ~1.27 s | 119,443 | **85.1%** | **0%** | 0.68 | 0.57 |
| `focus-outline` (`boxit compact -f export,chart`) | ~1.26 s | 144,079 | **82.0%** | **0%** | **0.77** | 0.53 |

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
