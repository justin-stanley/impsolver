# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""The exact CP-SAT portfolio solver (``portfolio --solver cp``). Placeholder candidates only."""

import os
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings

pytest.importorskip("ortools")

from impsolver.cli import main  # noqa: E402
from impsolver.portfolio import Loaded, schedule_order, search, solve  # noqa: E402
from impsolver.portfolio_cp import solve_cp  # noqa: E402
from impsolver.portfolio_mip import monotone_house  # noqa: E402
from tests.test_portfolio import _random_pf, c, pf, portfolios  # noqa: E402
from tests.test_portfolio_mip import _ctx, agrees_with, check, committee_portfolios  # noqa: E402


@settings(max_examples=40, deadline=None)
@given(portfolios())
def test_cp_matches_exhaustive_search(p: Any) -> None:
    ctx = _ctx(p)
    exact = search(ctx, exhaustive=True)[0]
    agrees_with(ctx, exact, solve_cp(ctx, 60, start=exact if exact.order else None))


@settings(max_examples=20, deadline=None)
@given(committee_portfolios())
def test_cp_matches_exhaustive_search_with_committees(p: Any) -> None:
    ctx = _ctx(p)
    exact = search(ctx, exhaustive=True)[0]
    agrees_with(ctx, exact, solve_cp(ctx, 60, start=exact if exact.order else None))


@pytest.mark.parametrize("seed", range(8))
def test_cp_is_exact_without_releases_or_after(seed: int) -> None:
    p = _random_pf(4, 1000 + seed, deadline="2027-05-28", house_concurrency=1 + seed % 3)
    ctx = _ctx(p)
    assert monotone_house(ctx)
    exact = search(ctx, exhaustive=True)[0]
    out = solve_cp(ctx, 60, start=exact)
    assert out.status == "optimal"
    agrees_with(ctx, exact, out)
    assert out.plan is exact  # a tie keeps the beam's plan, so runs are reproducible


@pytest.mark.skipif(
    bool(os.environ.get("CI")) and not os.environ.get("IMPSOLVER_SLOW_TESTS"),
    reason="about 30 s on 8 cores; CI runs it in one job only (IMPSOLVER_SLOW_TESTS)",
)
def test_sixteen_candidates_over_two_years() -> None:
    """The window the MIP cannot prove within its limit: a whole two-year Congress.

    About 30 s on 8 cores. The beam, a heuristic above ``exact_limit``, falls short here
    (8.110 against the proved 8.202), which is what an exact solver is for.
    """
    ctx = _ctx(_random_pf(16, 4, deadline="2028-12-15"))
    beam = search(ctx)[0]
    out = solve_cp(ctx, 600, start=beam)
    assert out.status == "optimal" and out.warm and out.plan is not None
    assert out.plan.value > beam.value + 0.05
    assert abs(schedule_order(ctx, out.plan.order).value - out.plan.value) < 1e-9
    check(ctx, out.plan)


def test_shared_floor_falls_back_with_a_note() -> None:
    p = pf([c("a", 0.5), c("b", 0.4)], senate={"trial_share": 0.5, "max_concurrent_trials": 2})
    r = solve(Loaded(p, {}, {"a": 0.5, "b": 0.4}), joint=False, sensitivities=False, solver="cp")
    assert r.solver == "beam" and r.solver_notes and "CP-SAT not used" in r.solver_notes[0]


def test_solve_with_cp_reports_one_proved_plan() -> None:
    p = _random_pf(6, 3, deadline="2027-06-30")
    r = solve(Loaded(p, {}, {x.id: x.p or 0.0 for x in p.candidates}), joint=False, solver="cp")
    assert r.solver == "cp" and len(r.plans) == 1 and not r.solver_notes
    beam = solve(Loaded(p, {}, {x.id: x.p or 0.0 for x in p.candidates}), joint=False)
    assert r.plans[0].expected_removals >= beam.plans[0].expected_removals - 1e-9


def test_cli_cp(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "pf.yaml"
    f.write_text(
        "schema_version: 1\nstart: 2027-01-04\ndeadline: 2028-12-15\ndraws: 200\n"
        "candidates:\n  - {id: a, p: 0.5, house_days: 5, senate_days: 5}\n"
        "  - {id: b, p: 0.4, house_days: 9, senate_days: 12}\n"
    )
    assert main(["portfolio", str(f), "--solver", "cp", "--time-limit", "30"]) == 0
    assert "Solver: proved optimal by CP-SAT" in capsys.readouterr().out
    assert main(["portfolio", str(f), "--solver", "cp", "--exhaustive"]) != 0


def test_missing_ortools_fails_before_the_search(monkeypatch: pytest.MonkeyPatch) -> None:
    import impsolver.portfolio as portfolio
    import impsolver.portfolio_cp as portfolio_cp
    from impsolver.portfolio import PortfolioError

    def missing() -> None:
        raise PortfolioError("--solver cp needs OR-Tools")

    def no_search(*_: Any, **__: Any) -> None:
        raise AssertionError("the search ran")

    monkeypatch.setattr(portfolio_cp, "_cp", missing)
    monkeypatch.setattr(portfolio, "search", no_search)
    p = pf([c("a", 0.5)])
    with pytest.raises(PortfolioError, match="OR-Tools"):
        solve(Loaded(p, {}, {"a": 0.5}), joint=False, sensitivities=False, solver="cp")


def test_an_infeasible_program_is_reported_as_a_bug(monkeypatch: pytest.MonkeyPatch) -> None:
    from ortools.sat.python import cp_model

    monkeypatch.setattr(cp_model.CpSolver, "solve", lambda self, m, *a: cp_model.INFEASIBLE)
    monkeypatch.setattr(cp_model.CpSolver, "Solve", lambda self, m, *a: cp_model.INFEASIBLE)
    monkeypatch.setattr(cp_model.CpSolver, "StatusName", lambda self, s=None: "INFEASIBLE")
    p = pf([c("a", 0.5), c("b", 0.4)])
    r = solve(Loaded(p, {}, {"a": 0.5, "b": 0.4}), joint=False, sensitivities=False, solver="cp")
    assert r.solver == "beam"
    assert "found the program infeasible" in r.solver_notes[0]
    assert "report this as a bug" in r.solver_notes[0]
