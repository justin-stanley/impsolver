# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""Exact portfolio scheduling with OR-Tools CP-SAT (``portfolio --solver cp``).

The model is the day-indexed program of :mod:`impsolver.portfolio_mip` written with interval
variables instead of one binary per candidate and day, which lets it prove long windows (a
two-year Congress) that the MIP cannot:

- each candidate's House phase and trial take one row of the same start-day tables the MIP uses
  (``_tables``), through a table constraint, so working days, recesses, committees and deadlines
  follow :func:`impsolver.portfolio.place` exactly;
- the House phases are optional intervals under a cumulative with capacity
  ``house_concurrency``; trials that hold the floor are optional intervals under a no-overlap;
- a committee case with no floor days may not start inside another trial (it waits for the
  floor, as ``place`` does);
- with fatigue, or when House starts follow the trial order (``monotone_house``), each pair of
  tried cases is ordered by a Boolean that also orders their trial starts (and House starts);
  a case's position is the number of tried cases before it, and its value is read from a table
  of fatigued P by position.

As with the MIP the optimum is an upper bound on every plan the search can build, and the answer
reported is always a plan of the search's own kind (the trial order re-scheduled with
``schedule_order``, or the starting beam plan), proved best only when it reaches that bound.
Values are scaled to integers (``SCALE``); the rounding is far inside ``TOL``.
"""

from __future__ import annotations

import datetime as dt
import time
from typing import Any

from .portfolio import Ctx, Plan, PortfolioError, _fatigued, excluded_pair, schedule_order
from .portfolio_mip import TOL, MipOutcome, _pick, _tables, monotone_house, unsupported

SCALE = 10**7


def _cp() -> Any:
    try:
        from ortools.sat.python import cp_model
    except ImportError:  # pragma: no cover - depends on the optional extra
        raise PortfolioError(
            "--solver cp needs OR-Tools: install it with `pip install 'impsolver[cp]'`"
        ) from None
    return cp_model


def solve_cp(
    ctx: Ctx, time_limit: float | None = None, start: Plan | None = None, workers: int = 8
) -> MipOutcome:
    """Solve the portfolio exactly with CP-SAT, or say why not (see the module docstring)."""
    why = unsupported(ctx)
    if why is not None:
        return MipOutcome("unsupported", note=why.replace("the MIP", "CP-SAT"))
    cp_model = _cp()
    tabs = _tables(ctx)
    ids = [cid for cid in ctx.eligible if cid in tabs]
    if not ids:
        return MipOutcome("optimal", schedule_order(ctx, ()), bound=0.0)
    m = cp_model.CpModel()
    top = max(max(r[1] for r in t.trial) for t in tabs.values()) + 2
    top = max(top, max(max(r[2] for r in t.house) for t in tabs.values()) + 2)
    sel: dict[str, Any] = {}
    hs: dict[str, Any] = {}
    he: dict[str, Any] = {}
    ts: dict[str, Any] = {}
    te: dict[str, Any] = {}
    h_iv: list[Any] = []
    t_iv: list[Any] = []
    for k, cid in enumerate(ids):
        t = tabs[cid]
        s = sel[cid] = m.NewBoolVar(f"s{k}")
        hs[cid], he[cid] = m.NewIntVar(0, top, f"hs{k}"), m.NewIntVar(0, top, f"he{k}")
        rdy = m.NewIntVar(0, top, f"r{k}")
        ts[cid], te[cid] = m.NewIntVar(0, top, f"ts{k}"), m.NewIntVar(-1, top, f"te{k}")
        # Absent candidates take an all-zero row, which every other constraint tolerates.
        m.AddAllowedAssignments(
            [s, hs[cid], he[cid], rdy], [(1, *r) for r in t.house] + [(0, 0, 0, 0)]
        )
        m.AddAllowedAssignments([s, ts[cid], te[cid]], [(1, *r) for r in t.trial] + [(0, 0, 0)])
        m.Add(ts[cid] >= rdy)
        hsize = m.NewIntVar(1, top + 1, f"hz{k}")
        m.Add(hsize == he[cid] + 1 - hs[cid])
        h_iv.append(m.NewOptionalIntervalVar(hs[cid], hsize, he[cid] + 1, s, f"hi{k}"))
        if t.trial_days:
            tsize = m.NewIntVar(1, top + 1, f"tz{k}")
            m.Add(tsize == te[cid] + 1 - ts[cid])
            t_iv.append(m.NewOptionalIntervalVar(ts[cid], tsize, te[cid] + 1, s, f"ti{k}"))
    for cid in ids:
        for dep in ctx.cands[cid].after:
            if dep not in sel:
                m.Add(sel[cid] == 0)
                continue
            m.AddImplication(sel[cid], sel[dep])
            m.Add(hs[cid] >= te[dep] + 1).OnlyEnforceIf(sel[cid])
    for i, a in enumerate(ids):
        for b in ids[i + 1 :]:
            if excluded_pair(ctx, a, b):
                m.AddBoolOr([sel[a].Not(), sel[b].Not()])
    m.AddCumulative(h_iv, [1] * len(h_iv), ctx.pf.house_concurrency)
    m.AddNoOverlap(t_iv)
    # A case with no floor days starts only once the floor is free: not after another trial's
    # first day and on or before its last.
    for z in ids:
        if tabs[z].trial_days:
            continue
        for x in ids:
            if x == z or not tabs[x].trial_days:
                continue
            before = m.NewBoolVar(f"zf_{z}_{x}")
            m.Add(ts[z] <= ts[x]).OnlyEnforceIf(before)
            m.Add(ts[z] >= te[x] + 1).OnlyEnforceIf(before.Not())
    n = len(ids)
    monotone = monotone_house(ctx)
    gain: list[Any] = []
    first: dict[tuple[str, str], Any] = {}
    pos: dict[str, Any] = {}
    if ctx.delta == 0.0 and not monotone:
        gain = [round(ctx.cands[c].weight * ctx.p0[c] * SCALE) * sel[c] for c in ids]
    else:
        for a in ids:
            for b in ids:
                if a != b:
                    first[(a, b)] = m.NewBoolVar(f"o_{a}_{b}")
        for i, a in enumerate(ids):
            for b in ids[i + 1 :]:
                ab, ba = first[(a, b)], first[(b, a)]
                m.AddBoolOr([ab, ba, sel[a].Not(), sel[b].Not()])
                m.AddBoolOr([ab.Not(), ba.Not()])
        for (a, b), o in first.items():
            m.AddImplication(o, sel[a])
            m.AddImplication(o, sel[b])
            # A trial that holds the floor ends before the next one starts; one with no floor
            # days may share its day with the trial that follows it.
            m.Add(ts[b] >= ts[a] + (1 if tabs[a].trial_days else 0)).OnlyEnforceIf(o)
            if monotone:
                m.Add(hs[b] >= hs[a]).OnlyEnforceIf(o)
        # Positions as an assignment (case x position), whose linear relaxation is tight when
        # every case fits; each position holds at most one case and they fill from 0 up.
        slot: dict[str, list[Any]] = {}
        for k, c in enumerate(ids):
            p = pos[c] = m.NewIntVar(0, n - 1, f"p{k}")
            m.Add(p == sum(first[(o, c)] for o in ids if o != c))
            slot[c] = [m.NewBoolVar(f"x{k}_{j}") for j in range(n)]
            m.Add(sum(slot[c]) == sel[c])
            m.Add(p == sum(j * x for j, x in enumerate(slot[c])))
            w, p0 = ctx.cands[c].weight, ctx.p0[c]
            gain += [
                round(w * _fatigued(p0, ctx.delta, j) * SCALE) * x for j, x in enumerate(slot[c])
            ]
        for j in range(n):
            m.Add(sum(slot[c][j] for c in ids) <= 1)
            if j + 1 < n:
                m.Add(sum(slot[c][j + 1] for c in ids) <= sum(slot[c][j] for c in ids))
    m.Maximize(sum(gain))
    size = {
        "candidates": n,
        "variables": len(m.Proto().variables),
        "constraints": len(m.Proto().constraints),
    }
    warm = start is not None and _hint(ctx, m, start, tabs, sel, hs, ts, first)
    solver = cp_model.CpSolver()
    if time_limit is not None:
        solver.parameters.max_time_in_seconds = float(time_limit)
    solver.parameters.num_workers = workers
    solver.parameters.random_seed = ctx.pf.seed
    t0 = time.monotonic()
    status = solver.Solve(m)
    secs = time.monotonic() - t0
    if status in (cp_model.INFEASIBLE, cp_model.MODEL_INVALID):
        # Every search plan is a solution, so neither should happen: report it as a bug.
        return MipOutcome(
            "model_error",
            start,
            seconds=secs,
            warm=warm,
            size=size,
            note=f"CP-SAT found the program {solver.StatusName(status).lower()}",
        )
    if status != cp_model.OPTIMAL:  # FEASIBLE or UNKNOWN: stopped at the time limit
        return MipOutcome("time_limit", start, seconds=secs, warm=warm, size=size)
    base = ctx.pf.start.toordinal() - 1
    sched: dict[str, tuple[dt.date, dt.date, dt.date, dt.date]] = {}
    for c in ids:
        if solver.Value(sel[c]):
            sched[c] = (
                dt.date.fromordinal(solver.Value(hs[c]) + base),
                dt.date.fromordinal(solver.Value(he[c]) + base),
                dt.date.fromordinal(solver.Value(ts[c]) + base),
                dt.date.fromordinal(solver.Value(te[c]) + base),
            )

    def rank(c: str) -> int:
        return int(solver.Value(pos[c])) if c in pos else 0

    trials = tuple(sorted(sched, key=lambda c: (sched[c][2], rank(c), bool(tabs[c].trial_days), c)))
    bound = sum(
        ctx.cands[c].weight * _fatigued(ctx.p0[c], ctx.delta, i) for i, c in enumerate(trials)
    )
    plan = schedule_order(ctx, trials)
    # Ties (within the integer rounding of the objective) go to the beam's plan: parallel
    # workers can return any of several equally good orders, and the beam's is reproducible.
    if start is not None and start.value >= plan.value - TOL:
        plan = start
    if (start is not None and not warm) or plan.value > bound + TOL:
        result = "model_error"
    elif plan.value >= bound - TOL:
        result = "optimal"
    else:
        result = "unreached"
    return MipOutcome(result, plan, bound=bound, seconds=secs, warm=warm, size=size, schedule=sched)


def _hint(
    ctx: Ctx,
    m: Any,
    plan: Plan,
    tabs: dict[str, Any],
    sel: dict[str, Any],
    hs: dict[str, Any],
    ts: dict[str, Any],
    first: dict[tuple[str, str], Any],
) -> bool:
    """Give ``plan`` to the solver as a hint; False if a slot has no matching table row."""
    base = ctx.pf.start.toordinal() - 1
    rows: dict[str, tuple[int, int]] = {}
    for s in plan.slots:
        t = tabs.get(s.id)
        if t is None:
            return False
        h = _pick(t.house, s.house_start, base, exact=False)
        tr = _pick(t.trial, s.trial_start, base, exact=t.trial_days == 0)
        if h is None or tr is None:
            return False
        if t.house[h][1] != s.house_end.toordinal() - base:
            return False
        if t.trial[tr][1] != s.trial_end.toordinal() - base:
            return False
        rows[s.id] = (t.house[h][0], t.trial[tr][0])
    rank = {s.id: s.attempt for s in plan.slots}
    for c, v in sel.items():
        m.AddHint(v, 1 if c in rows else 0)
        if c in rows:
            m.AddHint(hs[c], rows[c][0])
            m.AddHint(ts[c], rows[c][1])
    for (a, b), o in first.items():
        m.AddHint(o, 1 if a in rank and b in rank and rank[a] < rank[b] else 0)
    return True
