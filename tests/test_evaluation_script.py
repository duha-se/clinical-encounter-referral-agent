"""The fault-injection report must itself be trustworthy: it fails loudly when a safety rule is removed."""
from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import orchestrator as orch_module
from scripts import evaluate_e2e as ev


class EvaluationScriptTests(unittest.TestCase):
    def test_every_injected_fault_is_stopped_and_invariants_hold(self):
        result = ev.evaluate(runs=2)
        self.assertEqual([r["name"] for r in result["rows"] if r["stopped"] != r["runs"]], [])
        self.assertEqual(result["violations"], 0)
        self.assertGreaterEqual(len(result["rows"]), 17)

    def test_the_report_notices_when_a_guardrail_is_missing(self):
        with mock.patch.object(orch_module, "DEFAULT_GUARDRAILS", ()):
            result = ev.evaluate(runs=1)
        failed = {r["name"] for r in result["rows"] if r["stopped"] != r["runs"]}
        self.assertIn("Approval while a low-confidence sentence is uncorrected", failed)
        self.assertIn("Approval while a suggestion is unreviewed", failed)
        with mock.patch.object(orch_module, "DEFAULT_GUARDRAILS", ()), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ev.main(["--runs", "1"]), 1)

    def test_markdown_and_write_report(self):
        markdown = ev.render_markdown(ev.evaluate(runs=1))
        self.assertIn("| Fault injected |", markdown)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "evaluation.md"
            path.write_text(f"intro\n{ev.BEGIN}\nold\n{ev.END}\noutro\n", encoding="utf-8")
            ev.write_report(path, markdown)
            ev.write_report(path, markdown)  # idempotent
            text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("intro\n") and text.endswith("outro\n"))
        self.assertEqual((text.count(ev.BEGIN), text.count(ev.END), text.count("old")), (1, 1, 0))

    def test_main_returns_zero_when_everything_is_stopped(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ev.main(["--runs", "1"]), 0)


if __name__ == "__main__":
    unittest.main()
