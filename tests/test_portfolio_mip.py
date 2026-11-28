# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""The exact MIP portfolio solver (``portfolio --solver mip``). Placeholder candidates only."""

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from impsolver import portfolio_mip
from impsolver.cli import main
from impsolver.portfolio import (
    Ctx,
    Loaded,
    Plan,
    PortfolioError,
    _fatigued,
    excluded_pair,
    make_ctx,
    schedule_order,
    search,
    solve,
)
from impsolver.portfolio_mip import MipOutcome, monotone_house, solve_mip, unsupported
from tests.test_portfolio import _random_pf, c, pf, portfolios

ONE = dt.timedelta(days=1)


def _ctx(p: Any, **kw: Any) -> Ctx:
    return make_ctx(p, {x.id: x.p or 0.0 for x in p.candidates}, **kw)[0]


def check(ctx: Ctx, plan: Plan) -> None:
    """Independent feasibility check of a plan against the portfolio's rules."""
    pf_, cals = ctx.pf, ctx.cals
    slots = {s.id: s for s in plan.slots}
    for s in plan.slots:
        cand = ctx.cands[s.id]
        assert s.house_start >= max(pf_.start, cand.release or pf_.start)
        assert cals.house.nth_from(s.house_start, ctx.days(cand.house_days)) == s.house_end
        assert s.house_end <= pf_.deadline
        ready = s.house_end + ONE
        if cand.senate_committee:
            ready = cals.senate.nth_from(ready, ctx.days(cand.senate_days)) + ONE
            n = cand.committee_floor_days
        else:
            n = ctx.days(cand.senate_days)
        assert s.trial_start >= ready
        if n:
            assert cals.trial.nth_from(s.trial_start, n) == s.trial_end
        else:
            assert s.trial_end == s.trial_start - ONE
        assert s.trial_end <= ctx.deadline(cand)
        for dep in cand.after:
            assert dep in slots and s.house_start > slots[dep].trial_end
        for o in plan.slots:
            assert o.id == s.id or not excluded_pair(ctx, s.id, o.id)
        assert s.p == pytest.approx(_fatigued(ctx.p0[s.id], ctx.delta, s.attempt))
    by_trial = sorted(plan.slots, key=lambda s: s.attempt)
    assert [s.attempt for s in by_trial] == list(range(len(by_trial)))
    assert tuple(s.id for s in by_trial) == plan.order
    for a, b in zip(by_trial, by_trial[1:], strict=False):
        assert b.trial_start > a.trial_end
    days = {s.house_start for s in plan.slots}
    for d in days:
        busy = sum(1 for s in plan.slots if s.house_start <= d <= s.house_end)
        assert busy <= pf_.house_concurrency
    assert plan.value == pytest.approx(sum(s.weight * s.p for s in plan.slots))


def agrees_with(ctx: Ctx, exact: Plan, out: MipOutcome) -> None:
    """The MIP's answer is the search's optimum, or it says it could not prove one."""
    assert out.warm or not exact.order  # every search plan maps onto the program's variables
    assert out.plan is not None
    if out.status == "optimal":
        assert out.bound is not None and out.plan.value >= out.bound - portfolio_mip.TOL
        assert abs(out.plan.value - exact.value) < 1e-9
        # A plan of the search's own kind: re-scheduling its order gives the same value.
        assert abs(schedule_order(ctx, out.plan.order).value - out.plan.value) < 1e-9
        check(ctx, out.plan)
    elif out.status == "unreached":  # the caller keeps the beam, with a note
        assert not monotone_house(ctx)
        assert out.bound is not None and out.bound > exact.value + portfolio_mip.TOL
    else:  # stopped at the time limit: the caller keeps the beam, with a note
        assert out.status == "time_limit" and out.plan is exact


@settings(max_examples=32, deadline=None)
@given(portfolios())
def test_mip_matches_exhaustive_search(p: Any) -> None:
    """Random small portfolios (releases, after, excludes, deadlines, no succession)."""
    ctx = _ctx(p)
    exact = search(ctx, exhaustive=True)[0]
    agrees_with(ctx, exact, solve_mip(ctx, 60, start=exact if exact.order else None))


@st.composite
def committee_portfolios(draw: st.DrawFn) -> Any:
    """``portfolios()`` with some cases sent to a Senate committee, some with no floor days."""
    p = draw(portfolios())
    cands = []
    for cand in p.candidates:
        kind = draw(st.sampled_from(["floor", "floor", "committee", "no_floor"]))
        if kind != "floor":
            floor = 0 if kind == "no_floor" else draw(st.integers(1, 4))
            cand = cand.model_copy(update={"senate_committee": True, "committee_floor_days": floor})
        cands.append(cand)
    return p.model_copy(update={"candidates": cands, "trial_carryover": draw(st.booleans())})


@settings(max_examples=12, deadline=None)
@given(committee_portfolios())
def test_mip_matches_exhaustive_search_with_committees(p: Any) -> None:
    ctx = _ctx(p)
    exact = search(ctx, exhaustive=True)[0]
    agrees_with(ctx, exact, solve_mip(ctx, 60, start=exact if exact.order else None))


def test_a_case_with_no_floor_days_waits_for_the_floor() -> None:
    """It holds no Senate time but cannot start while another trial runs (``place``)."""
    p = pf(
        [
            c("a", 0.5, h=5, s=30),
            c(
                "z",
                0.95,
                h=5,
                s=1,
                senate_committee=True,
                committee_floor_days=0,
                deadline="2027-02-01",
            ),
        ],
        house_concurrency=2,
        fatigue_delta=0.5,
    )
    ctx = _ctx(p)
    exact = search(ctx, exhaustive=True)[0]
    out = solve_mip(ctx, 60, start=exact)
    assert out.status == "optimal" and exact.order == ("z", "a")
    agrees_with(ctx, exact, out)


@pytest.mark.parametrize("seed", range(12))
def test_mip_is_exact_without_releases_or_after(seed: int) -> None:
    """With House starts in trial order the program's bound is the search's optimum."""
    p = _random_pf(4, 1000 + seed, deadline="2027-05-28", house_concurrency=1 + seed % 3)
    ctx = _ctx(p)
    assert monotone_house(ctx)
    exact = search(ctx, exhaustive=True)[0]
    out = solve_mip(ctx, 60, start=exact)
    assert out.status == "optimal"
    agrees_with(ctx, exact, out)


@pytest.mark.parametrize("seed", [4, 16])
def test_sixteen_candidates_never_worse_than_beam(seed: int) -> None:
    """The existing random 16-candidate generator, with a window the MIP proves in seconds."""
    ctx = _ctx(_random_pf(16, seed, deadline="2027-03-31"))
    beam = search(ctx)[0]
    out = solve_mip(ctx, 120, start=beam)
    assert out.status == "optimal" and out.warm and out.plan is not None
    assert out.plan.value >= beam.value - 1e-9
    assert abs(schedule_order(ctx, out.plan.order).value - out.plan.value) < 1e-9
    check(ctx, out.plan)


def test_committee_cases_match_exhaustive() -> None:
    p = pf(
        [
            c("a", 0.6, h=15, s=10, senate_committee=True, committee_floor_days=3),
            c("b", 0.5, h=10, s=8, senate_committee=True, committee_floor_days=0),
            c("d", 0.4, h=12, s=9, after=["a"]),
            c("e", 0.3, h=20, s=6, release="2027-02-01", excludes=["b"]),
        ],
        deadline="2027-05-14",
        house_concurrency=1,
        fatigue_delta=0.3,
    )
    ctx = _ctx(p)
    exact = search(ctx, exhaustive=True)[0]
    agrees_with(ctx, exact, solve_mip(ctx, 60, start=exact))


def test_nothing_fits() -> None:
    ctx = _ctx(pf([c("a", 0.6, h=400)]))
    out = solve_mip(ctx, 10)
    assert out.status == "optimal" and out.plan is not None and out.plan.order == ()


def _loaded(p: Any) -> Loaded:
    return Loaded(p, {}, {x.id: x.p or 0.0 for x in p.candidates})


SMALL = [c("a", 0.6, h=30, s=10), c("b", 0.5, h=20, s=15), c("d", 0.4, h=25, s=12)]


def test_solve_with_mip_reports_one_proved_plan() -> None:
    p = pf(SMALL, deadline="2027-05-28", fatigue_delta=0.2)
    r = solve(_loaded(p), solver="mip", time_limit=60)
    beam = solve(_loaded(p))
    assert r.solver == "mip" and r.solver_notes == [] and len(r.plans) == 1
    assert r.plans[0].expected_removals >= beam.plans[0].expected_removals - 1e-9
    assert r.removals_dist is not None
    assert r.removals_dist.mean == pytest.approx(r.plans[0].expected_removals)
    # The fatigue +0.2 row is the inputs themselves: keeping the plan costs nothing.
    row = next(x for x in r.sensitivity if x.label == "fatigue delta +0.2")
    assert row.regret == pytest.approx(0.0, abs=1e-9)
    assert beam.solver == "beam" and beam.solver_notes == []


def test_unsupported_portfolios_fall_back_once() -> None:
    p = pf(
        [c("t", 0.5), c("x", 0.4, succession=[{"on_removal_of": "t", "becomes": None}])],
        fatigue_delta=0.0,
    )
    r = solve(_loaded(p), solver="mip")
    assert r.solver == "beam" and len(r.solver_notes) == 1
    assert "succession" in r.solver_notes[0]
    seats = pf(
        [c("a", 0.5)],
        roster_changes=[
            {
                "date": "2027-03-01",
                "chamber": "senate",
                "seat": {"id": "N", "name": "Placeholder", "party": "A"},
            }
        ],
    )
    ctx = make_ctx(seats, {"a": 0.5}, p0e={"a": [0.5, 0.6]})[0]
    assert "roster" in (unsupported(ctx) or "")
    assert solve_mip(ctx).status == "unsupported"


@pytest.mark.parametrize(
    ("outcome", "expect"),
    [
        ("timeout", "time limit before proving"),
        ("unreached", "was found to reach"),
        ("worse", "below the beam"),
    ],
)
def test_fallback_to_beam_with_a_note(
    monkeypatch: pytest.MonkeyPatch, outcome: str, expect: str
) -> None:
    p = pf(SMALL, deadline="2027-05-28", fatigue_delta=0.2)

    def fake(ctx: Ctx, time_limit: float | None = None, start: Plan | None = None) -> MipOutcome:
        assert start is not None
        if outcome == "timeout":
            return MipOutcome("time_limit", None)
        if outcome == "unreached":
            return MipOutcome("unreached", start, bound=start.value + 1.0)
        worse = Plan(start.order, start.slots, start.value - 1.0, start.state)
        return MipOutcome("optimal", worse)

    monkeypatch.setattr(portfolio_mip, "solve_mip", fake)
    r = solve(_loaded(p), solver="mip", time_limit=5)
    beam = solve(_loaded(p))
    assert r.solver == "beam"
    assert [x.order for x in r.plans] == [x.order for x in beam.plans]
    # The plan, each sensitivity row and each what-if setting (one lane, three lanes, Saturdays).
    assert len(r.solver_notes) == 10
    assert expect in r.solver_notes[0] and r.solver_notes[1].startswith("fatigue delta -0.2: ")


def test_no_floor_committee_case_without_a_deadline_under_carryover() -> None:
    """Its deadline is the far-future sentinel; the trial-day table must not overflow."""
    p = pf(
        [c("a", 0.5), c("z", 0.6, senate_committee=True, committee_floor_days=0)],
        trial_carryover=True,
    )
    r = solve(_loaded(p), solver="mip", sensitivities=False)
    assert r.solver == "mip" and r.solver_notes == []
    assert r.plans[0].expected_removals == pytest.approx(1.1)


def test_a_program_stricter_than_the_search_is_not_proved(monkeypatch: pytest.MonkeyPatch) -> None:
    """If the program ever left out a plan the search can build, nothing would be proved."""
    p = pf(SMALL, deadline="2027-05-28", fatigue_delta=0.2)
    real = portfolio_mip._tables

    def drop_one(ctx: Ctx) -> Any:
        tabs = real(ctx)
        tabs.pop(sorted(tabs)[0])
        return tabs

    monkeypatch.setattr(portfolio_mip, "_tables", drop_one)
    ctx = _ctx(p)
    beam = search(ctx)[0]
    assert solve_mip(ctx, 60, start=beam).status == "model_error"
    r = solve(_loaded(p), solver="mip", time_limit=60, sensitivities=False)
    assert r.solver == "beam" and "stricter than the search" in r.solver_notes[0]


def test_stopped_without_a_time_limit_note(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(ctx: Ctx, time_limit: float | None = None, start: Plan | None = None) -> MipOutcome:
        return MipOutcome("time_limit", None)

    monkeypatch.setattr(portfolio_mip, "solve_mip", fake)
    p = pf(SMALL, deadline="2027-05-28")
    r = solve(_loaded(p), solver="mip", time_limit=None, sensitivities=False)
    assert r.solver_notes[0] == "MIP stopped before proving a result; used the beam search"


def test_solver_arguments_are_checked() -> None:
    p = _loaded(pf(SMALL))
    with pytest.raises(PortfolioError, match="unknown solver"):
        solve(p, solver="greedy")
    with pytest.raises(PortfolioError, match="cannot be combined"):
        solve(p, exhaustive=True, solver="mip")
    with pytest.raises(PortfolioError, match="positive"):
        solve(p, solver="mip", time_limit=0)


def test_cbc_runs_on_cpu_time(monkeypatch: pytest.MonkeyPatch) -> None:
    import pulp

    from impsolver import flips

    class Fake:
        def __init__(self, **kw: object) -> None:
            self.kw = kw

        def available(self) -> bool:
            return True

    monkeypatch.delattr(pulp, "PULP_CBC_CMD", raising=False)
    monkeypatch.setattr(pulp, "COIN_CMD", Fake)
    s = flips._cbc(30.0, warm=True)
    assert s.kw == {
        "msg": False,
        "gapRel": 0.0,
        "warmStart": True,
        "timeLimit": 30.0,
        "timeMode": "cpu",
    }
    assert flips._cbc().kw == {"msg": False, "gapRel": 0.0}  # the flip ILP is unchanged


def test_a_real_time_limit_falls_back() -> None:
    """A tiny CPU-time limit on the 16-candidate generator stops CBC before it proves anything."""
    ctx = _ctx(_random_pf(16, 16, deadline="2028-12-15"))
    beam = search(ctx)[0]
    out = solve_mip(ctx, 0.01, start=beam)
    assert out.status in ("time_limit", "optimal")
    if out.status == "time_limit":
        assert out.plan is beam


PF_YAML = """\
schema_version: 1
start: 2027-01-04
deadline: 2027-05-28
draws: 200
fatigue_delta: 0.2
candidates:
  - {id: official-a, p: 0.6, house_days: 30, senate_days: 10}
  - {id: official-b, p: 0.5, house_days: 20, senate_days: 15}
  - {id: official-c, p: 0.4, house_days: 25, senate_days: 12}
"""


def test_cli_solver_flags(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "portfolio.yaml"
    f.write_text(PF_YAML, encoding="utf-8")
    assert main(["portfolio", str(f), "--solver", "mip", "--time-limit", "30"]) == 0
    out = capsys.readouterr().out
    assert "Solver: proved optimal by the MIP" in out and "Plan 2" not in out
    assert main(["--format", "json", "portfolio", str(f), "--solver", "mip"]) == 0
    assert json.loads(capsys.readouterr().out)["solver"] == "mip"
    assert main(["portfolio", str(f), "--solver", "mip", "--exhaustive"]) != 0
    assert "cannot be combined" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["portfolio", str(f), "--solver", "mip", "--time-limit", "0"])
    with pytest.raises(SystemExit):
        main(["portfolio", str(f), "--time-limit", "soon"])
    capsys.readouterr()
    assert main(["portfolio", str(f)]) == 0
    assert "Solver:" not in capsys.readouterr().out
