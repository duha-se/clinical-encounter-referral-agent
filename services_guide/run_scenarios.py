"""End-to-end scenarios for the Services Guide (Person 3), without the rest of the app.

Each scenario in ``services_guide/scenarios/*.json`` plays one visit as if P2's
documentation agent had produced the approved note (``note.schema.json``):

1. the approved note comes in (or a draft note, which must be refused);
2. ``suggest_referrals`` + guardrail checkpoint 1 (before display);
3. the doctor's selections from the plan + checkpoints 2 and 3;
4. the doctor's manual searches, and selections from them.

Every result is compared with the scenario's ``expected`` values. Run::

    python -m services_guide.run_scenarios            # report for every scenario
    python -m pytest tests/test_services_guide.py      # the same scenarios as tests

The report prints ids, statuses and codes only, never note or query text.
When the catalog is replaced (real codes), update the expectations here.
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from services_guide import referral_agent
from services_guide.guardrails import check_before_confirmation, check_selection, check_suggestions
from services_guide.referral_agent import (
    SelectionError,
    manual_search,
    select_manual,
    select_referral,
    suggest_referrals,
)
from services_guide.search_tool import Catalog, default_catalog

SCENARIO_DIR = Path(__file__).resolve().parent / "scenarios"


@dataclass(frozen=True)
class Check:
    step: str
    ok: bool
    detail: str = ""


def load_scenarios(folder: Path = SCENARIO_DIR) -> list[dict[str, Any]]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]


def _codes(entries: list[dict[str, Any]]) -> list[list[str]]:
    return [[c["authority"], c["code"]] for c in entries]


def _check(checks: list[Check], step: str, actual: Any, expected: Any) -> None:
    ok = actual == expected
    checks.append(Check(step, ok, "" if ok else f"expected {expected!r}, got {actual!r}"))


def _plan_steps(scenario: dict[str, Any], catalog: Catalog, checks: list[Check]) -> None:
    note, expected = scenario["note"], scenario["expected"]
    try:
        suggestions = suggest_referrals(note, catalog)
    except (referral_agent.InvalidNoteError, referral_agent.NoteNotApprovedError) as exc:
        _check(checks, "note refused", type(exc).__name__, expected.get("error"))
        return
    if "error" in expected:
        _check(checks, "note refused", None, expected["error"])
        return

    _check(checks, "guardrail 1: before display", check_suggestions(note, suggestions), [])
    _check(checks, "overall status", suggestions["status"], expected["status"])
    actual_items = [
        {"statement_id": i["statement_id"], "status": i["status"],
         "suggested": [s["service_id"] for s in i["suggestions"]],
         "needs_review": [r["service_id"] for r in i["needs_review"]]}
        for i in suggestions["items"]
    ]
    _check(checks, "suggestions per plan statement", actual_items, expected["items"])

    for n, action in enumerate(scenario.get("doctor_selections", []), 1):
        step = f"plan selection #{n} (statement {action['statement_id']}, {action['service_id']})"
        try:
            selection = select_referral(note, action["statement_id"], action["service_id"], catalog)
        except SelectionError:
            _check(checks, step, "refused", action["expect"])
            continue
        _check(checks, step, "pending" if selection["confirmed"] is False else "confirmed", action["expect"])
        if action["expect"] == "pending":
            _check(checks, f"{step}: codes", _codes(selection["codes"]), action["expect_codes"])
            _check(checks, f"{step}: guardrail 2", check_selection(selection, note), [])
            _check(checks, f"{step}: guardrail 3", check_before_confirmation(selection, note), [])


def _manual_steps(scenario: dict[str, Any], catalog: Catalog, checks: list[Check]) -> None:
    for n, search in enumerate(scenario.get("manual_searches", []), 1):
        step = f"manual search #{n}"
        result = manual_search(search["query"], catalog)
        _check(checks, f"{step}: status", result["status"], search["expect_status"])
        _check(checks, f"{step}: matches", [m["service_id"] for m in result["matches"]],
               search.get("expect_matches", []))
        _check(checks, f"{step}: candidates", [c["service_id"] for c in result["candidates"]],
               search.get("expect_candidates", []))
        _check(checks, f"{step}: needs review", [e["service_id"] for e in result["excluded"]],
               search.get("expect_excluded", []))
        if "select" in search:
            try:
                selection = select_manual(search["query"], search["select"], catalog)
            except SelectionError:
                _check(checks, f"{step}: selection", "refused", search["expect_selection"])
                continue
            _check(checks, f"{step}: selection", "pending", search["expect_selection"])
            if search["expect_selection"] == "pending":
                _check(checks, f"{step}: codes", _codes(selection["codes"]), search["expect_codes"])
                _check(checks, f"{step}: guardrail 2", check_selection(selection, None), [])


def run_scenario(scenario: dict[str, Any], catalog: Catalog | None = None) -> list[Check]:
    """Run one scenario; every comparison becomes a Check."""
    catalog = catalog or default_catalog()
    checks: list[Check] = []
    if scenario.get("note") is not None:
        _plan_steps(scenario, catalog, checks)
    _manual_steps(scenario, catalog, checks)
    return checks


def main() -> int:
    failures = 0
    for scenario in load_scenarios():
        checks = run_scenario(scenario)
        bad = [c for c in checks if not c.ok]
        failures += len(bad)
        print(f"[{'PASS' if not bad else 'FAIL'}] {scenario['id']}: {scenario['title']} "
              f"({len(checks) - len(bad)}/{len(checks)} checks)")
        for check in checks:
            print(f"    {'ok  ' if check.ok else 'FAIL'} {check.step}" + (f": {check.detail}" if check.detail else ""))
    print(f"\n{'ALL SCENARIOS PASSED' if not failures else f'{failures} CHECK(S) FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
