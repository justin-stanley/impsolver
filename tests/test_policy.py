# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""The policy simulation: re-planning after House failures, trial-length ranges, momentum."""

import datetime as dt
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from impsolver.cli import main
from impsolver.model import Portfolio
from impsolver.policy import choose_by_policy, needs_policy, policy_draws, simulate_policy
from impsolver.portfolio import Loaded, make_ctx, schedule_order, solve

D = dt.date
REPO = Path(__file__).resolve().parents[1]
SCEN = REPO / "examples" / "scenario-cabinet-a.yaml"


def pf(cands: list[dict[str, Any]], **kw: Any) -> Portfolio:
    data: dict[str, Any] = {
        "schema_version": 1,
        "start": "2027-01-04",
        "deadline": "2027-12-17",
        "draws": 200,
        "policy_draws": 4000,
        "calendar": {"trial_saturdays": False},
        "candidates": cands,
    }
    data.update(kw)
    return Portfolio.model_validate(data)


def c(cid: str, p: float = 0.5, h: int = 5, s: int = 10, **kw: Any) -> dict[str, Any]:
    return {"id": cid, "p": p, "house_days": h, "senate_days": s, **kw}


def sim(p: Portfolio, order: tuple[str, ...]):  # type: ignore[no-untyped-def]
    loaded = Loaded(p, {}, {x.id: x.p or 0.0 for x in p.candidates})
    ctx, _ = make_ctx(p, loaded.p0)
    return simulate_policy(loaded, ctx, order), ctx


def close(x: float, target: float, n: int, var: float = 0.25) -> bool:
    return abs(x - target) < 4 * math.sqrt(var / n) + 1e-9


@pytest.mark.parametrize("delta", [0.0, 0.4, -0.3])
def test_matches_the_plan_without_anything_new(delta: float) -> None:
    p = pf([c("a", 0.7), c("b", 0.4), c("c", 0.55)], fatigue_delta=delta, house_concurrency=2)
    assert not needs_policy(p, "abc")
    order = ("a", "b", "c")
    res, ctx = sim(p, order)
    plan = schedule_order(ctx, order)
    assert close(res.expected_removals, plan.value, res.draws, var=0.75)
    for cp, slot in zip(res.cases, plan.slots, strict=True):
        assert cp.p_house == 1.0 and cp.p_tried == 1.0
        assert cp.trial_end_p10 == cp.trial_end_p90 == slot.trial_end
        assert close(cp.p_removed, slot.p, res.draws)


def test_a_failed_house_vote_frees_the_senate() -> None:
    # b only fits if a holds no trial.
    p = pf(
        [c("a", 0.3, s=40, p_house=0.5), c("b", 0.5, s=10, deadline="2027-02-12")],
        house_concurrency=2,
    )
    assert needs_policy(p, "ab")
    res, ctx = sim(p, ("a", "b"))
    a, b = res.cases
    assert close(a.p_house, 0.5, res.draws) and close(a.p_removed, 0.3, res.draws)
    assert close(b.p_tried, 0.5, res.draws) and close(b.p_removed, 0.25, res.draws)
    # The fixed calendar holds the Senate for a either way, so b never fits there.
    assert schedule_order(ctx, ("a", "b")).order == ("a",)


def test_long_trials_can_push_later_cases_out() -> None:
    p = pf(
        [
            c("a", 0.5, s=10, senate_days_range={"low": 5, "mode": 10, "high": 60}),
            c("b", 0.5, s=10, deadline="2027-03-05"),
        ],
        house_concurrency=2,
    )
    res, _ = sim(p, ("a", "b"))
    a, b = res.cases
    assert a.trial_end_p10 is not None and a.trial_end_p90 is not None
    assert a.trial_end_p10 < a.trial_end_p90
    assert 0.0 < b.p_late < 1.0 and math.isclose(b.p_late + b.p_tried, 1.0)


def test_convictions_build_momentum_and_acquittals_drain_it() -> None:
    base = [c("a", 0.5), c("b", 0.5)]
    up, _ = sim(pf(base, momentum={"conviction": 1.0}), ("a", "b"))
    # P(b) = 0.5 * sigma(1) + 0.5 * 0.5
    assert close(up.cases[1].p_removed, 0.5 * 0.7311 + 0.25, up.draws)
    down, _ = sim(pf(base, momentum={"acquittal": -1.0}), ("a", "b"))
    assert close(down.cases[1].p_removed, 0.25 + 0.5 * 0.2689, down.draws)
    both, _ = sim(pf(base, momentum={"conviction": 1.0, "acquittal": -1.0}), ("a", "b"))
    # Outcomes now move together, so the spread widens.
    assert both.sd > down.sd


def test_pressure_builds_with_time_until_a_date() -> None:
    late = c("b", 0.5, h=120)  # trial starts in late June
    res, _ = sim(pf([late], momentum={"per_month": 0.2}), ("b",))
    assert res.cases[0].p_removed > 0.6
    capped, _ = sim(pf([late], momentum={"per_month": 0.2, "until": "2027-01-04"}), ("b",))
    assert close(capped.cases[0].p_removed, 0.5, capped.draws)


def test_p_house_validation() -> None:
    with pytest.raises(ValidationError, match="larger than p_house"):
        pf([c("a", 0.6, p_house=0.5)])
    with pytest.raises(ValidationError, match="needs a fixed p"):
        pf([{"id": "a", "scenario": "x.yaml", "house_days": 1, "senate_days": 1, "p_house": 0.5}])


def test_solve_reports_the_policy_only_when_needed() -> None:
    plain = pf([c("a")])
    r = solve(Loaded(plain, {}, {"a": 0.5}), sensitivities=False)
    assert r.policy is None and r.policy_note is None
    ranged = pf([c("a", senate_days_range={"low": 5, "mode": 10, "high": 20})])
    r = solve(Loaded(ranged, {}, {"a": 0.5}), sensitivities=False)
    assert r.policy is not None and r.policy.order == ["a"]
    off = ranged.model_copy(update={"policy_draws": 0})
    assert not needs_policy(off, "a")


def test_scenario_cases_and_cli(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    scen = tmp_path / "s.yaml"
    scen.write_text(
        SCEN.read_text(encoding="utf-8").replace("../compositions", str(REPO / "compositions")),
        encoding="utf-8",
    )
    f = tmp_path / "pf.yaml"
    f.write_text(
        "schema_version: 1\nstart: 2027-01-04\ndeadline: 2028-12-15\ndraws: 500\n"
        "policy_draws: 300\nmomentum: {conviction: 0.3}\n"
        "candidates:\n  - {id: a, scenario: s.yaml, house_days: 5, senate_days: 5,\n"
        "      senate_days_range: {low: 3, mode: 5, high: 12}}\n"
        "  - {id: b, p: 0.4, house_days: 5, senate_days: 5}\n",
        encoding="utf-8",
    )
    assert main(["portfolio", str(f)]) == 0
    out = capsys.readouterr().out
    assert "As a policy (300 draws)" in out and "impeached" in out
    assert main(["--format", "json", "portfolio", str(f)]) == 0
    import json

    pol = json.loads(capsys.readouterr().out)["policy"]
    a = next(x for x in pol["cases"] if x["id"] == "a")
    assert 0.0 <= a["p_removed"] <= a["p_tried"] <= a["p_house"] <= 1.0


def test_succession_and_roster_changes_are_skipped_with_a_note() -> None:
    succ = pf(
        [
            c("a", 0.5, p_house=0.9),
            c("b", 0.5, succession=[{"on_removal_of": "a", "becomes": None}]),
        ]
    )
    r = solve(Loaded(succ, {}, {"a": 0.5, "b": 0.5}), sensitivities=False)
    assert r.policy is None and r.policy_note is not None and "succession" in r.policy_note


def test_a_case_held_no_trial_excludes_nothing_and_releases_after() -> None:
    a = c("a", 0.3, p_house=0.5)
    ex, _ = sim(pf([a, c("b", 0.5, excludes=["a"])], house_concurrency=2), ("a", "b"))
    # b runs in the draws where a's House vote fails.
    assert close(ex.cases[1].p_tried, 0.5, ex.draws)
    dep, _ = sim(pf([a, c("b", 0.5, after=["a"])], house_concurrency=2), ("a", "b"))
    # b follows a's House vote when a holds no trial, so it always runs.
    assert dep.cases[1].p_house == dep.cases[1].p_tried == 1.0


def test_fatigue_with_p_house_matches_the_plan() -> None:
    p = pf(
        [c("x", 0.5), c("y", 0.5), c("z", 0.4, p_house=0.8)],
        fatigue_delta=0.5,
    )
    res, ctx = sim(p, ("x", "y", "z"))
    plan = schedule_order(ctx, ("x", "y", "z"))
    assert math.isclose(plan.slots[2].p, 0.197, abs_tol=1e-3)
    assert close(res.cases[2].p_removed, plan.slots[2].p, res.draws)


def test_needs_policy_looks_at_the_order_only() -> None:
    p = pf([c("a"), c("b", senate_days_range={"low": 5, "mode": 10, "high": 20})])
    assert needs_policy(p, ["b"]) and not needs_policy(p, ["a"])


def test_notes_when_the_policy_is_off(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    f = tmp_path / "pf.yaml"
    f.write_text(
        "schema_version: 1\nstart: 2027-01-04\ndeadline: 2028-12-15\ndraws: 200\n"
        "policy_draws: 0\ncandidates:\n  - {id: a, p: 0.5, house_days: 5, senate_days: 5,\n"
        "      senate_days_range: {low: 4, mode: 5, high: 9}}\n",
        encoding="utf-8",
    )
    for args in (["validate", "--portfolio", str(f)], ["portfolio", str(f)]):
        assert main(args) == 0
        assert "note: policy_draws is 0" in capsys.readouterr().err


def _solve(p: Portfolio, **kw: Any):  # type: ignore[no-untyped-def]
    return solve(Loaded(p, {}, {x.id: x.p or 0.0 for x in p.candidates}), **kw)


def test_the_top_plans_are_ranked_as_policies() -> None:
    # On the fixed calendar the two orders tie; momentum decides which goes first.
    cands = [c("hi", 0.9), c("lo", 0.1)]
    up = _solve(pf(cands, top=2, momentum={"conviction": 1.0}), sensitivities=False)
    down = _solve(pf(cands, top=2, momentum={"conviction": -1.0}), sensitivities=False)
    assert up.plans[0].order == ["hi", "lo"] and down.plans[0].order == ["lo", "hi"]
    for r in (up, down):
        assert r.policy is not None and r.policy.order == r.plans[0].order
        assert len(r.policy_plans) == 3  # the top two and the swap
        best = max(x.policy_value for x in r.policy_plans)
        assert r.policy.expected_removals == best


def test_on_time_target_drops_plans_that_risk_a_late_trial() -> None:
    # Momentum favours trying the strong case a first, but its trial can run long and push b
    # past b's deadline.
    cands = [
        c("a", 0.8, s=10, senate_days_range={"low": 5, "mode": 10, "high": 80}),
        c("b", 0.3, s=10, deadline="2027-04-02"),
    ]
    kw: dict[str, Any] = {"top": 3, "house_concurrency": 2, "momentum": {"conviction": 2.0}}
    free = _solve(pf(cands, **kw), sensitivities=False)
    assert free.plans[0].order == ["a", "b"]
    strict = _solve(pf(cands, on_time_target=0.95, **kw), sensitivities=False)
    rows = {tuple(x.order): x for x in strict.policy_plans}
    assert not rows[("a", "b")].meets_target and rows[("b", "a")].meets_target
    assert rows[("a", "b")].policy_value > rows[("b", "a")].policy_value
    assert strict.plans[0].order == ["b", "a"]
    assert strict.policy is not None and strict.policy.order == ["b", "a"]
    assert any("among the plans that meet on_time_target" in n for n in strict.policy.notes)
    # The chosen plan joins the top plans without pushing one out.
    assert len(strict.plans) == 4 and strict.plans[1].order == ["a", "b"]
    # Leaving b out cannot meet the target that b's own deadline sets.
    assert rows[("a",)].left_out == ["b"] and not rows[("a",)].meets_target
    # One case whose long tail misses its own deadline: no plan can meet the target.
    tight = [
        c(
            "a",
            0.8,
            s=10,
            deadline="2027-03-01",
            **{"senate_days_range": cands[0]["senate_days_range"]},
        )
    ]
    r = _solve(pf(tight, on_time_target=0.999), sensitivities=False)
    assert r.policy is not None and r.plans[0].order == ["a"]
    assert "no plan meets on_time_target" in r.policy.notes[0]


def test_on_time_target_alone_runs_the_policy() -> None:
    p = pf([c("a")], on_time_target=0.9)
    assert needs_policy(p, ["a"])
    r = _solve(p, sensitivities=False)
    assert r.policy is not None and r.policy.cases[0].p_on_time == 1.0


def test_what_if_switches_between_half_and_full_day_trials() -> None:
    p = pf([c("a", s=10), c("b", s=10)], house_concurrency=2, policy_draws=0)
    r = _solve(p, sensitivities=True)
    row = next(x for x in r.what_if if x.label.startswith("half-day trials"))
    assert row.senate is not None and row.senate.trial_share == 0.5
    shared = pf(
        [c("a", s=10)], senate={"trial_share": 0.5, "max_concurrent_trials": 2}, policy_draws=0
    )
    r = _solve(shared, sensitivities=True)
    assert any(x.label.startswith("full-day trials") for x in r.what_if)


def test_sensitivity_rows_do_not_count_the_gap_the_policy_accepted() -> None:
    cands = [
        c("a", 0.8, s=10, senate_days_range={"low": 5, "mode": 10, "high": 80}),
        c("b", 0.3, s=10, deadline="2027-04-02"),
    ]
    kw: dict[str, Any] = {"top": 3, "house_concurrency": 2, "momentum": {"conviction": 2.0}}
    r = _solve(pf(cands, on_time_target=0.95, **kw), sensitivities=True)
    assert r.plans[0].order == ["b", "a"]  # behind a > b on the fixed calendar
    same = next(x for x in r.sensitivity if x.label == "fatigue delta +0.0")
    assert same.regret == 0.0 and not same.fragile


def test_a_house_phase_that_no_longer_fits_counts_as_late() -> None:
    p = pf([c("a", h=5, s=10), c("b", h=400, s=10)], on_time_target=0.9)
    res, _ = sim(p, ("a", "b"))
    b = res.cases[1]
    assert b.p_house == 0.0 and b.p_on_time == 0.0
    assert not res.meets(0.9)


def test_case_streams_do_not_repeat_the_shared_stream() -> None:
    # numpy pads [seed, 7] with zeros, so the first case once drew the shared stream's numbers.
    p = pf([c("a", p_house=0.5), c("b")], seed=3)
    loaded = Loaded(p, {}, {x.id: x.p or 0.0 for x in p.candidates})
    ctx, _ = make_ctx(p, loaded.p0)
    d = policy_draws(loaded, ctx, ["a"])["a"]
    for key in ([3, 7], [3, 8]):
        g = np.random.Generator(np.random.PCG64(key))
        assert not np.array_equal(d.house, g.random(p.policy_draws) < 0.5)


def test_choose_by_policy_marks_the_cases_a_plan_leaves_out() -> None:
    p = pf([c("a"), c("b")])
    loaded = Loaded(p, {}, {x.id: x.p or 0.0 for x in p.candidates})
    ctx, _ = make_ctx(p, loaded.p0)
    _, rows, _, _ = choose_by_policy(loaded, ctx, [("a", "b"), ("b",)], [1.0, 0.5])
    assert rows[0].left_out == [] and rows[1].left_out == ["a"]
    assert rows[1].meets_target  # no on_time_target, so nothing to meet
