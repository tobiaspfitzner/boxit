from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from time import perf_counter
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "benchmarks" / "fixture_mini"


def load_bench():
    import importlib.util

    spec = importlib.util.spec_from_file_location("boxit_bench", ROOT / "benchmarks" / "bench.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bench = load_bench()


class BenchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def run_cli(self, arguments: list[str]) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = bench.main(arguments)
        return result, stdout.getvalue(), stderr.getvalue()

    def write_qa(self, terms: list[str] | None = None) -> Path:
        path = self.base / "qa.json"
        path.write_text(
            json.dumps(
                [
                    {
                        "id": "q1",
                        "level": "A",
                        "question": "Which fixture names occur?",
                        "must_mention": terms or ["alpha", "missing"],
                        "reference_answer": "alpha",
                    }
                ]
            ),
            encoding="utf-8",
        )
        return path

    def test_timeout_option_and_post_json(self) -> None:
        parser = bench._build_parser()
        args = parser.parse_args(["run", str(FIXTURE)])
        self.assertEqual(args.timeout, 30.0)
        for value in ("0", "-1", "bad", "nan", "inf"):
            with self.subTest(value=value), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    parser.parse_args(["run", str(FIXTURE), "--timeout", value])

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"choices": []}'

        with patch.object(bench, "urlopen", return_value=FakeResponse()) as request:
            bench._post_json("http://localhost", {}, timeout=1.5)
        self.assertEqual(request.call_args.kwargs["timeout"], 1.5)

    def test_offline_run_metrics_snapshot_and_report(self) -> None:
        snapshot = self.base / "snapshot.json"
        report = self.base / "report.md"
        with patch.object(bench, "urlopen") as request:
            result, output, error = self.run_cli(
                [
                    "run",
                    str(FIXTURE),
                    "--modes",
                    "full,outline,budget-120k,focus-outline",
                    "--focus",
                    "alpha",
                    "--save",
                    str(snapshot),
                    "--report-md",
                    str(report),
                ]
            )
        self.assertEqual(result, 0, error)
        request.assert_not_called()
        data = json.loads(snapshot.read_text(encoding="utf-8"))
        self.assertEqual(data["target"], "fixture_mini")
        self.assertTrue(data["git_head"])
        self.assertTrue(data["timestamp"])
        self.assertEqual(set(data["modes"]), {"full", "outline", "budget-120k", "focus-outline"})
        for record in data["modes"].values():
            for key in (
                "duration_ms",
                "est_tokens_processed",
                "est_tokens_original",
                "savings_pct",
                "actions",
                "code_fallback_rate",
                "symbol_retention_pct",
            ):
                self.assertIn(key, record)
            self.assertIn("included", record["actions"])
            self.assertIn("symbol-summary", record["actions"])
        self.assertEqual(data["modes"]["full"]["symbol_retention_pct"], 100.0)
        self.assertLessEqual(
            data["modes"]["outline"]["est_tokens_processed"],
            data["modes"]["full"]["est_tokens_processed"],
        )
        self.assertIn("| Mode |", output)
        self.assertIn("# boxit benchmark: fixture_mini", report.read_text(encoding="utf-8"))

    def test_symbol_mode_without_qa_is_offline(self) -> None:
        snapshot = self.base / "symbol.json"
        with patch.object(bench, "_post_json") as request:
            result, _, error = self.run_cli(
                ["run", str(FIXTURE), "--modes", "symbol-summarize", "--save", str(snapshot)]
            )
        self.assertEqual(result, 0, error)
        request.assert_not_called()
        record = json.loads(snapshot.read_text(encoding="utf-8"))["modes"]["symbol-summarize"]
        self.assertEqual(record["status"], "ai_opt_in_required")
        self.assertIsNone(record["est_tokens_processed"])

    def test_context_exceeded_does_not_call_model(self) -> None:
        qa = self.write_qa()
        snapshot = self.base / "context.json"
        with patch.object(bench, "_post_json") as request:
            result, _, error = self.run_cli(
                [
                    "run",
                    str(FIXTURE),
                    "--modes",
                    "full",
                    "--qa",
                    str(qa),
                    "--model",
                    "mock",
                    "--max-context-tokens",
                    "0",
                    "--save",
                    str(snapshot),
                ]
            )
        self.assertEqual(result, 0, error)
        request.assert_not_called()
        record = json.loads(snapshot.read_text(encoding="utf-8"))["modes"]["full"]
        self.assertEqual(record["status"], "context_exceeded")
        self.assertEqual(record["qa"]["status"], "context_exceeded")
        self.assertIsNone(record["qa_score"])
        self.assertIsNone(record["efficiency"])

    def test_mocked_qa_scoring_judge_and_report(self) -> None:
        qa = self.write_qa()
        snapshot = self.base / "qa-snapshot.json"
        report = self.base / "qa-report.md"

        def fake_post(endpoint, payload, timeout=30.0):
            prompt = payload["messages"][0]["content"]
            content = "2" if prompt.startswith("Judge") else "Alpha"
            return {"choices": [{"message": {"content": content}}]}

        with patch.object(bench, "_post_json", side_effect=fake_post) as request:
            result, _, error = self.run_cli(
                [
                    "run",
                    str(FIXTURE),
                    "--modes",
                    "full",
                    "--qa",
                    str(qa),
                    "--model",
                    "mock",
                    "--judge",
                    "--timeout",
                    "1.25",
                    "--save",
                    str(snapshot),
                    "--report-md",
                    str(report),
                ]
            )
        self.assertEqual(result, 0, error)
        self.assertEqual(request.call_count, 2)
        for call in request.call_args_list:
            self.assertEqual(call.args[1]["temperature"], 0)
            self.assertEqual(call.kwargs["timeout"], 1.25)
        record = json.loads(snapshot.read_text(encoding="utf-8"))["modes"]["full"]
        question = record["qa"]["questions"][0]
        self.assertEqual(question["base_score"], 0.5)
        self.assertEqual(question["missing_must_mention"], ["missing"])
        self.assertEqual(question["judge_score"], 2)
        self.assertEqual(record["qa_score"], 0.5)
        self.assertAlmostEqual(
            record["efficiency"], 0.5 / (record["est_tokens_processed"] / 100000), places=3
        )
        report_text = report.read_text(encoding="utf-8")
        self.assertIn("missing", report_text)
        self.assertIn("Alpha", report_text)

    def test_compare_reports_deltas_and_missing_values(self) -> None:
        before = {
            "modes": {
                "full": {
                    "est_tokens_processed": 1000,
                    "savings_pct": 10,
                    "code_fallback_rate": 0.2,
                    "symbol_retention_pct": 90,
                    "qa_score": 0.5,
                    "efficiency": 50,
                }
            }
        }
        after = {
            "modes": {
                "full": {
                    "est_tokens_processed": 800,
                    "savings_pct": 20,
                    "code_fallback_rate": 0.1,
                    "symbol_retention_pct": 95,
                    "qa_score": None,
                    "efficiency": 60,
                },
                "outline": {"est_tokens_processed": 400},
            }
        }
        rows = bench._compare_rows(before, after)
        full = next(row for row in rows if row["mode"] == "full")
        self.assertEqual(full["tokens"], -200)
        self.assertEqual(full["savings"], 10)
        self.assertEqual(full["fallback"], -0.1)
        self.assertEqual(full["retention"], 5)
        self.assertIsNone(full["qa"])
        self.assertEqual(full["efficiency"], 10)
        path_a, path_b = self.base / "a.json", self.base / "b.json"
        path_a.write_text(json.dumps(before), encoding="utf-8")
        path_b.write_text(json.dumps(after), encoding="utf-8")
        result, output, error = self.run_cli(["compare", str(path_a), str(path_b)])
        self.assertEqual(result, 0, error)
        self.assertIn("Tokens Δ", output)
        self.assertIn("—", output)

    def test_dynamic_budget_and_focus_outline_without_focus(self) -> None:
        snapshot = self.base / "modes.json"
        result, _, error = self.run_cli(
            [
                "run",
                str(FIXTURE),
                "--modes",
                "budget-1k,focus-outline",
                "--save",
                str(snapshot),
            ]
        )
        self.assertEqual(result, 0, error)
        records = json.loads(snapshot.read_text(encoding="utf-8"))["modes"]
        self.assertEqual(set(records), {"budget-1k", "focus-outline"})
        self.assertTrue(all(record["status"] == "ok" for record in records.values()))

    def test_symbol_mode_with_qa_uses_only_mocked_http(self) -> None:
        project = self.base / "project"
        (project / ".boxit").mkdir(parents=True)
        (project / ".boxit" / "config.toml").write_text(
            "[ai]\nendpoint = \"http://127.0.0.1:11434/v1\"\n"
            "model = \"configured\"\nsymbol_min_tokens = 1\nworkers = 1\n"
            "cache = false\ncache_dir = \".boxit/cache\"\n",
            encoding="utf-8",
        )
        (project / "big.py").write_text(
            "def big():\n    value = 1\n"
            + "".join(f"    value += {index}\n" for index in range(2, 20))
            + "    return value\n",
            encoding="utf-8",
        )
        qa = self.write_qa(["big"])
        snapshot = self.base / "symbol-qa.json"

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                content = json.dumps({"role": "works", "calls": [], "risks": []})
                return json.dumps({"choices": [{"message": {"content": content}}]}).encode()

        with (
            patch("boxit.ai.urlopen", return_value=FakeResponse()) as symbol_request,
            patch.object(
                bench, "_post_json", return_value={"choices": [{"message": {"content": "big"}}]}
            ) as qa_request,
            patch.object(bench, "pack_project", wraps=bench.pack_project) as pack_request,
        ):
            result, _, error = self.run_cli(
                [
                    "run",
                    str(project),
                    "--modes",
                    "symbol-summarize",
                    "--qa",
                    str(qa),
                    "--model",
                    "mock",
                    "--timeout",
                    "2.5",
                    "--save",
                    str(snapshot),
                ]
            )
        self.assertEqual(result, 0, error)
        symbol_request.assert_called_once()
        qa_request.assert_called_once()
        self.assertEqual(qa_request.call_args.args[1]["temperature"], 0)
        self.assertEqual(symbol_request.call_args.kwargs["timeout"], 2.5)
        self.assertEqual(qa_request.call_args.kwargs["timeout"], 2.5)
        self.assertEqual(pack_request.call_count, 3)
        for call in pack_request.call_args_list:
            self.assertEqual(call.kwargs["ai_config"].timeout, 2.5)
        record = json.loads(snapshot.read_text(encoding="utf-8"))["modes"]["symbol-summarize"]
        self.assertGreaterEqual(record["actions"]["symbol-summary"], 1)
        self.assertEqual(record["qa_score"], 1.0)

        overflow_snapshot = self.base / "symbol-context.json"
        with (
            patch("boxit.ai.urlopen", return_value=FakeResponse()) as symbol_request,
            patch.object(bench, "_post_json") as qa_request,
        ):
            result, _, error = self.run_cli(
                [
                    "run",
                    str(project),
                    "--modes",
                    "symbol-summarize",
                    "--qa",
                    str(qa),
                    "--model",
                    "mock",
                    "--max-context-tokens",
                    "0",
                    "--save",
                    str(overflow_snapshot),
                ]
            )
        self.assertEqual(result, 0, error)
        symbol_request.assert_not_called()
        qa_request.assert_not_called()
        overflow = json.loads(overflow_snapshot.read_text(encoding="utf-8"))["modes"]["symbol-summarize"]
        self.assertEqual(overflow["status"], "context_exceeded")

    def test_symbol_basis_includes_types_and_export_lists(self) -> None:
        ts = (FIXTURE / "sample.ts").read_text(encoding="utf-8")
        self.assertIn("Item", bench._js_names(ts, Path("sample.ts")))
        js = "const foo = 1; const bar = 2; export { bar as baz }; export { foo as default };"
        self.assertEqual(bench._js_names(js, Path("sample.js")), {"foo", "bar", "baz"})
        self.assertEqual(bench._retention("alpha", {"alpha", "beta"}), 50.0)
        self.assertEqual(bench._retention("alphabet", {"alpha"}), 0.0)
        self.assertEqual(bench._retention("alpha2", {"alpha"}), 0.0)
        self.assertEqual(bench._retention("obj.alpha", {"alpha"}), 100.0)
        self.assertEqual(bench._retention("obj.Class.method", {"Class.method"}), 100.0)
        self.assertEqual(bench._retention("obj.Class.methodology", {"Class.method"}), 0.0)

    def test_retention_large_text_is_linear(self) -> None:
        names = {f"symbol_{index}" for index in range(1000)}
        unit = "lorem ipsum dolor sit amet "
        content = (unit * (2_000_000 // len(unit) + 1))[:2_000_000]
        content += " " + " ".join(f"symbol_{index}" for index in range(0, 1000, 2))
        started = perf_counter()
        result = bench._retention(content, names)
        elapsed = perf_counter() - started
        self.assertEqual(result, 50.0)
        self.assertLess(elapsed, 0.5, f"retention took {elapsed:.3f}s")

    def test_judge_failure_keeps_base_qa_score(self) -> None:
        question = {
            "id": "q1",
            "level": "A",
            "question": "Question?",
            "must_mention": ["alpha"],
            "reference_answer": "alpha",
        }
        with patch.object(
            bench,
            "_post_json",
            side_effect=[
                {"choices": [{"message": {"content": "Alpha"}}]},
                OSError("judge unavailable"),
            ],
        ):
            qa, score, efficiency, warnings = bench._evaluate_qa(
                "alpha", [question], endpoint="http://localhost", model="mock", judge=True, processed=100000
            )
        self.assertEqual(score, 1.0)
        self.assertEqual(efficiency, 1.0)
        self.assertEqual(qa["questions"][0]["status"], "ok")
        self.assertIn("judge_error", qa["questions"][0])
        self.assertTrue(warnings)

    def test_qa_requires_model(self) -> None:
        qa = self.write_qa()
        result, _, error = self.run_cli(
            ["run", str(FIXTURE), "--modes", "full", "--qa", str(qa)]
        )
        self.assertEqual(result, 2)
        self.assertIn("--model is required", error)


if __name__ == "__main__":
    unittest.main()
