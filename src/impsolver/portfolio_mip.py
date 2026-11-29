# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""Exact portfolio scheduling as a day-indexed mixed-integer program (``portfolio --solver mip``).

The program chooses which candidates to try, the day each one's House phase starts and the day
its Senate trial starts. The House runs at most ``house_concurrency`` phases on any calendar day
(identical lanes, so a per-day cap is enough for a lane assignment to exist) and the Senate holds
at most one trial on any day. Releases, deadlines, ``after``, ``excludes`` and Senate committees
follow :func:`impsolver.portfolio.place` day for day; durations come from the same working-day
calendars. Each tried candidate gets one position (its attempt number), tied to the order of the
trial starts, which sets its fatigued P.

Every plan the beam search builds is a feasible solution, so the program's optimum U is an upper
bound on every plan the search could build, exhaustive or not. The program is looser than the
search in one way: it may run House work out of trial order, which a plan built one case at a
time (:func:`impsolver.portfolio.schedule_order`) cannot. Without releases or ``after``, the
search's House starts never decrease along the trial order, so the program requires the same and
U is exactly the search's optimum. With them, U may be out of reach.

The answer is always a plan of the search's own kind: the program's trial order re-scheduled with
``schedule_order``, or the starting (beam) plan. It is reported as proved optimal only when its
value reaches U; otherwise the outcome is ``unreached`` and the caller keeps the beam.
"""

from __future__ import annotations

import bisect
import datetime as dt
import time
from dataclasses import dataclass, field
from typing import Any

import pulp

from .flips import FlipError, _binary, _cbc, _optimal
from .portfolio import (
    FAR,
    Ctx,
    Plan,
    PortfolioError,
    _fatigued,
    excluded_pair,
    has_succession,
    schedule_order,
    senate_settings_used,
)

# CBC's integrality and cutoff tolerances leave an incumbent up to about 1e-5 below the true
# optimum, so a plan within TOL of the bound counts as reaching it.
TOL = 1e-5


@dataclass
class MipOutcome:
    """What the program found.

    ``status`` is ``optimal`` (``plan`` is proved best among the plans the search can build),
    ``unreached`` (the program proved a bound ``bound`` that no plan built one case at a time was
    found to reach; ``plan`` is the best such plan seen, not proved optimal), ``time_limit`` (the
    solver stopped before proving anything; ``plan`` is the best plan seen, if any),
    ``unsupported`` (``note`` says why) or ``model_error`` (the program is stricter than the
    search: a plan the search built beats its optimum, or the starting plan did not map onto
    it; ``plan`` is the best plan seen, not proved optimal). ``warm`` says whether the starting
    plan was passed to the solver as its first solution.
    """

    status: str
    plan: Plan | None = None
    note: str = ""
    bound: float | None = None  # the program's proved optimum U (``optimal`` and ``unreached``)
    seconds: float = 0.0
    warm: bool = False
    size: dict[str, int] = field(default_factory=dict)
    # The program's own schedule: (House start, House end, trial start, trial end) per case.
    schedule: dict[str, tuple[dt.date, dt.date, dt.date, dt.date]] = field(default_factory=dict)


def unsupported(ctx: Ctx) -> str | None:
    """Why the program cannot model this portfolio, or None."""
    if has_succession(ctx):
        return "succession rules make later cases depend on verdicts, which the MIP does not model"
    if any(len(set(ctx.p0e.get(cid, ()))) > 1 for cid in ctx.eligible):
        return "roster changes make P depend on the trial date, which the MIP does not model"
    if senate_settings_used(ctx.pf):
        return (
            "Senate floor sharing, pretrial, transmittal or congress_end settings, "
            "which the MIP does not model"
        )
    return None


def monotone_house(ctx: Ctx) -> bool:
    """Whether the search's House starts never decrease along the trial order.

    A case placed one at a time starts on the earliest free lane, or later for a release or an
    ``after`` dependency. The earliest free lane only moves later, so without releases after the
    window's start or dependencies, every plan the search builds starts its House phases in trial
    order, and the program may require the same.
    """
    pf = ctx.pf
    return not any(
        ctx.cands[cid].after or (ctx.cands[cid].release or pf.start) > pf.start
        for cid in ctx.eligible
    )


def _solver(time_limit: float | None, warm: bool) -> Any:
    try:
        return _cbc(time_limit, warm)
    except FlipError:  # pragma: no cover - pulp[cbc] installs it
        raise PortfolioError(
            "--solver mip needs the CBC solver: reinstall with `pip install 'pulp[cbc]'` "
            "or put `cbc` on PATH"
        ) from None


def _proved(prob: pulp.LpProblem, solved: Any) -> bool:
    """Whether CBC proved its solution optimal.

    PuLP < 4 can report a run stopped at its time limit as optimal, with a solution status that
    says the solution is only feasible; that does not count.
    """
    if not _optimal(solved):
        return False
    if hasattr(solved, "status"):  # PuLP 4 reports a time limit as its own status
        return True
    optimal = getattr(pulp, "LpSolutionOptimal", 1)  # pragma: no cover - PuLP < 4
    return bool(getattr(prob, "sol_status", optimal) == optimal)  # pragma: no cover - PuLP < 4


def _continuous(prob: pulp.LpProblem, name: str, high: float = 1.0) -> pulp.LpVariable:
    """A continuous variable in [0, ``high``] owned by ``prob``."""
    add: Any = getattr(prob, "add_variable", None)
    if add is None:  # pragma: no cover - PuLP 2.9 builds free-standing variables
        add = pulp.LpVariable
    var: pulp.LpVariable = add(name, lowBound=0, upBound=high)
    return var


@dataclass
class _Cand:
    """Start-day tables for one candidate (day 1 is the portfolio's start)."""

    cid: str
    house: list[tuple[int, int, int]]  # (House start, House end, ready day for the trial)
    trial: list[tuple[int, int]]  # (trial start, trial end); end = start - 1 when it has no days
    trial_days: int


def _tables(ctx: Ctx) -> dict[str, _Cand]:
    pf, cals = ctx.pf, ctx.cals
    base = pf.start.toordinal() - 1
    last_house = pf.deadline.toordinal()
    raw: dict[str, tuple[list[tuple[int, int, int]], int]] = {}
    for cid in ctx.eligible:
        c = ctx.cands[cid]
        earliest = max(pf.start, c.release or pf.start).toordinal()
        n_h = ctx.days(c.house_days)
        rows: list[tuple[int, int, int]] = []
        lo = bisect.bisect_left(cals.house.days, earliest)
        for d in cals.house.days[lo:]:
            if d > last_house:
                break
            h_end = cals.house.nth_from(dt.date.fromordinal(d), n_h)
            if h_end > pf.deadline:
                break
            ready = h_end + dt.timedelta(days=1)
            if c.senate_committee:
                com_end = cals.senate.nth_from(ready, ctx.days(c.senate_days))
                if com_end >= FAR:
                    break
                ready = com_end + dt.timedelta(days=1)
            rows.append((d, h_end.toordinal(), ready.toordinal()))
        n_t = c.committee_floor_days if c.senate_committee else ctx.days(c.senate_days)
        raw[cid] = (rows, n_t)
    readies = [r[2] for rows, _ in raw.values() for r in rows]
    if not readies:
        return {}
    # A feasible schedule stays feasible, with the same order, when every trial moves as early as
    # it can; such a trial starts within the total trial length after the latest ready day.
    total = sum(n for _, n in raw.values())
    cap = cals.trial.nth_from(dt.date.fromordinal(max(readies)), total + 1)
    cap_o = min(cap, FAR - dt.timedelta(days=1)).toordinal()
    out: dict[str, _Cand] = {}
    for cid, (rows, n_t) in raw.items():
        if not rows:
            continue
        dl = ctx.deadline(ctx.cands[cid])
        first = min(r[2] for r in rows)
        trial: list[tuple[int, int]] = []
        if n_t > 0:
            lo = bisect.bisect_left(cals.trial.days, first)
            for d in cals.trial.days[lo:]:
                if d > cap_o:
                    break
                end = cals.trial.nth_from(dt.date.fromordinal(d), n_t)
                if end >= FAR or end > dl:
                    break
                trial.append((d, end.toordinal()))
        else:  # a committee case with no floor days holds no Senate time (see ``place``)
            last = min(cap_o, dl.toordinal() + 1)
            trial = [(d, d - 1) for d in range(first, last + 1)]
        if not trial:
            continue
        latest = trial[-1][0]
        house = [r for r in rows if r[2] <= latest]
        if house:
            # Day numbers count from the day before the start, so an unscheduled case's zero
            # sums sit below every real day and the big-M terms stay small.
            out[cid] = _Cand(
                cid,
                [(a - base, b - base, r - base) for a, b, r in house],
                [(a - base, b - base) for a, b in trial],
                n_t,
            )
    return out


def _cover(
    rows: dict[int, list[Any]], keys: list[int], start: int, end: int, var: pulp.LpVariable
) -> None:
    """Add ``var`` to every capacity row whose day lies in [start, end]."""
    i = bisect.bisect_left(keys, start)
    while i < len(keys) and keys[i] <= end:
        rows[keys[i]].append(var)
        i += 1


def _pick(rows: list[Any], day: dt.date, base: int, exact: bool) -> int | None:
    """Index of the row starting on ``day`` (or, unless ``exact``, the first one after it)."""
    i = bisect.bisect_left([r[0] for r in rows], day.toordinal() - base)
    if i == len(rows) or (exact and rows[i][0] != day.toordinal() - base):
        return None
    return i


def solve_mip(ctx: Ctx, time_limit: float | None = None, start: Plan | None = None) -> MipOutcome:
    """Solve the portfolio exactly, or say why not (see the module docstring).

    ``start`` (normally the beam's best plan) is given to the solver as a first solution, and is
    the answer when it reaches the program's bound and the program's own trial order does not.
    """
    why = unsupported(ctx)
    if why is not None:
        return MipOutcome("unsupported", note=why)
    tabs = _tables(ctx)
    ids = [cid for cid in ctx.eligible if cid in tabs]
    if not ids:
        return MipOutcome("optimal", schedule_order(ctx, ()), bound=0.0)
    prob = pulp.LpProblem("portfolio", pulp.LpMaximize)
    sel: dict[str, pulp.LpVariable] = {}
    hx: dict[str, list[pulp.LpVariable]] = {}
    tz: dict[str, list[pulp.LpVariable]] = {}
    for k, cid in enumerate(ids):
        sel[cid] = _binary(prob, f"s_{k}")
        hx[cid] = [_binary(prob, f"h_{k}_{j}") for j in range(len(tabs[cid].house))]
        tz[cid] = [_binary(prob, f"t_{k}_{j}") for j in range(len(tabs[cid].trial))]
        prob += pulp.lpSum(hx[cid]) == sel[cid]
        prob += pulp.lpSum(tz[cid]) == sel[cid]

    def cumulative(name: str, vs: list[pulp.LpVariable]) -> list[Any]:
        """c[j] = vs[0] + ... + vs[j], as continuous variables (keeps the linking rows sparse)."""
        out: list[Any] = []
        for j, v in enumerate(vs):
            c = _continuous(prob, f"{name}_{j}")
            prob.addConstraint((c - v == 0) if j == 0 else (c - out[-1] - v == 0))
            out.append(c)
        return out

    hcum = {cid: cumulative(f"hc_{k}", hx[cid]) for k, cid in enumerate(ids)}
    tcum = {cid: cumulative(f"tc_{k}", tz[cid]) for k, cid in enumerate(ids)}

    def by(cum: list[Any], keys: list[int], day: int) -> Any:
        """How much of ``cum`` has a key on or before ``day`` (keys are non-decreasing)."""
        kk = bisect.bisect_right(keys, day)
        return cum[kk - 1] if kk else 0

    def precede(first: list[Any], keys: list[int], then: list[Any], starts: list[int]) -> None:
        """A ``then`` choice starting on day d needs a ``first`` choice with key <= d.

        Both are cumulative sums over choices sorted by day, so "started by d" must not exceed
        "first done by d"; this is the strong (time-indexed) form of the precedence.
        """
        for j, day in enumerate(starts):
            prob.addConstraint(then[j] - by(first, keys, day) <= 0)

    # Trial after its own House phase (and committee); House after each dependency's verdict.
    for cid in ids:
        t = tabs[cid]
        precede(hcum[cid], [r[2] for r in t.house], tcum[cid], [r[0] for r in t.trial])
        for dep in ctx.cands[cid].after:
            if dep not in sel:
                prob += sel[cid] == 0
                continue
            ends = [r[1] + 1 for r in tabs[dep].trial]
            precede(tcum[dep], ends, hcum[cid], [r[0] for r in t.house])
    for a_i, a in enumerate(ids):
        for b in ids[a_i + 1 :]:
            if excluded_pair(ctx, a, b):
                prob += sel[a] + sel[b] <= 1
    # Lanes: at most house_concurrency House phases, and one trial, on any day. The busiest day
    # of a set of intervals is the start of one of them, so only start days need a row.
    hkeys = sorted({r[0] for t in tabs.values() for r in t.house})
    hrows: dict[int, list[Any]] = {d: [] for d in hkeys}
    for cid in ids:
        for r, v in zip(tabs[cid].house, hx[cid], strict=True):
            _cover(hrows, hkeys, r[0], r[1], v)
    for terms in hrows.values():
        if len(terms) > ctx.pf.house_concurrency:
            prob += pulp.lpSum(terms) <= ctx.pf.house_concurrency
    tkeys = sorted({r[0] for t in tabs.values() if t.trial_days for r in t.trial})
    trows: dict[int, list[Any]] = {d: [] for d in tkeys}
    for cid in ids:
        if tabs[cid].trial_days:
            for rt, v in zip(tabs[cid].trial, tz[cid], strict=True):
                _cover(trows, tkeys, rt[0], rt[1], v)
    for terms in trows.values():
        if len(terms) > 1:
            prob += pulp.lpSum(terms) <= 1
    # A committee case with no floor days holds no Senate time, but ``place`` still starts it only
    # once the floor is free: on its day d no other trial may be running that started before d
    # (one that starts on d may follow it).
    zdays = sorted({r[0] for t in tabs.values() if not t.trial_days for r in t.trial})
    if zdays:
        running: dict[int, list[Any]] = {d: [] for d in zdays}
        for cid in ids:
            if tabs[cid].trial_days:
                for rt, v in zip(tabs[cid].trial, tz[cid], strict=True):
                    _cover(running, zdays, rt[0] + 1, rt[1], v)
        for cid in ids:
            if not tabs[cid].trial_days:
                for rt, v in zip(tabs[cid].trial, tz[cid], strict=True):
                    if running[rt[0]]:
                        prob += v + pulp.lpSum(running[rt[0]]) <= 1
    # Value. With fatigue P depends on the position (the number of earlier trials): each tried
    # case takes one position, positions fill from 0 up, and position k's trial start day S[k]
    # never comes before position k - 1's (and is later when k - 1 holds the floor). When the
    # search's House starts follow the trial order (``monotone_house``), position k's House
    # start day H[k] never comes before k - 1's either.
    n = len(ids)
    monotone = monotone_house(ctx)
    pos: dict[str, list[pulp.LpVariable]] = {}
    if ctx.delta == 0.0 and not monotone:
        objective = [ctx.cands[cid].weight * ctx.p0[cid] * sel[cid] for cid in ids]
    else:
        objective = []
        big = max(r[0] for t in tabs.values() for r in t.trial) + 1
        big_h = max(r[0] for t in tabs.values() for r in t.house) + 1
        slot_day = [_continuous(prob, f"S_{m}", big) for m in range(n)]
        house_day = [_continuous(prob, f"H_{m}", big_h) for m in range(n)] if monotone else []
        for k, cid in enumerate(ids):
            pos[cid] = [_binary(prob, f"y_{k}_{m}") for m in range(n)]
            prob += pulp.lpSum(pos[cid]) == sel[cid]
            w, p0 = ctx.cands[cid].weight, ctx.p0[cid]
            objective += [w * _fatigued(p0, ctx.delta, m) * v for m, v in enumerate(pos[cid])]
            day = pulp.lpSum(r[0] * v for r, v in zip(tabs[cid].trial, tz[cid], strict=True))
            hday = pulp.lpSum(r[0] * v for r, v in zip(tabs[cid].house, hx[cid], strict=True))
            for m, v in enumerate(pos[cid]):
                prob += day - slot_day[m] <= big * (1 - v)
                prob += slot_day[m] - day <= big * (1 - v)
                if monotone:
                    prob += hday - house_day[m] <= big_h * (1 - v)
                    prob += house_day[m] - hday <= big_h * (1 - v)
        for m in range(n):
            used = pulp.lpSum(pos[cid][m] for cid in ids)
            prob += used <= 1
            if m + 1 < n:
                prob += pulp.lpSum(pos[cid][m + 1] for cid in ids) <= used
                # A trial that holds the floor ends before the next one starts; one with no
                # floor days may share its day with the trial that follows it.
                held = pulp.lpSum(pos[cid][m] for cid in ids if tabs[cid].trial_days)
                prob += slot_day[m + 1] - slot_day[m] - held >= 0
                if monotone:
                    prob += house_day[m + 1] - house_day[m] >= 0
    prob += pulp.lpSum(objective)
    size = {"candidates": n, "variables": prob.numVariables(), "constraints": prob.numConstraints()}
    warm = start is not None and _warm_start(ctx, start, tabs, sel, hx, tz, pos)
    t0 = time.monotonic()
    solved = prob.solve(_solver(time_limit, warm))
    secs = time.monotonic() - t0
    if not _proved(prob, solved):
        return MipOutcome("time_limit", start, seconds=secs, warm=warm, size=size)
    base = ctx.pf.start.toordinal() - 1

    def chosen(vs: list[pulp.LpVariable], rows: list[Any]) -> Any:
        return next(r for r, v in zip(rows, vs, strict=True) if (v.value() or 0.0) > 0.5)

    def rank(cid: str) -> int:
        return next((m for m, v in enumerate(pos.get(cid, [])) if (v.value() or 0.0) > 0.5), 0)

    sched: dict[str, tuple[dt.date, dt.date, dt.date, dt.date]] = {}
    for cid in ids:
        if (sel[cid].value() or 0.0) > 0.5:
            hs, he, _ = chosen(hx[cid], tabs[cid].house)
            ts, te = chosen(tz[cid], tabs[cid].trial)
            sched[cid] = (
                dt.date.fromordinal(hs + base),
                dt.date.fromordinal(he + base),
                dt.date.fromordinal(ts + base),
                dt.date.fromordinal(te + base),
            )
    # On a shared day a case with no floor days goes first (see above).
    trials = tuple(sorted(sched, key=lambda c: (sched[c][2], rank(c), bool(tabs[c].trial_days), c)))
    # The proved optimum, recomputed from the chosen cases and their positions.
    bound = sum(
        ctx.cands[c].weight * _fatigued(ctx.p0[c], ctx.delta, i) for i, c in enumerate(trials)
    )
    plan = schedule_order(ctx, trials)
    if start is not None and start.value > plan.value + TOL:
        plan = start
    if (start is not None and not warm) or plan.value > bound + TOL:
        status = "model_error"  # U is not an upper bound, so nothing here is proved
    elif plan.value >= bound - TOL:
        status = "optimal"
    else:
        status = "unreached"
    return MipOutcome(status, plan, bound=bound, seconds=secs, warm=warm, size=size, schedule=sched)


def _warm_start(
    ctx: Ctx,
    plan: Plan,
    tabs: dict[str, _Cand],
    sel: dict[str, pulp.LpVariable],
    hx: dict[str, list[pulp.LpVariable]],
    tz: dict[str, list[pulp.LpVariable]],
    pos: dict[str, list[pulp.LpVariable]],
) -> bool:
    """Set ``plan`` as the solver's first solution; False if a slot has no matching variable.

    A beam slot that starts on a non-working day maps to the next working day, which has the
    same end. Every beam plan should map; a False here would mean the program is stricter than
    :func:`impsolver.portfolio.place`, and the tests check that it never happens.
    """
    base = ctx.pf.start.toordinal() - 1
    picks: dict[str, tuple[int, int]] = {}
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
        picks[s.id] = (h, tr)
    rank = {s.id: s.attempt for s in plan.slots}
    for cid, v in sel.items():
        v.setInitialValue(1 if cid in picks else 0)
        h, tr = picks.get(cid, (-1, -1))
        for j, x in enumerate(hx[cid]):
            x.setInitialValue(1 if j == h else 0)
        for j, z in enumerate(tz[cid]):
            z.setInitialValue(1 if j == tr else 0)
        for m, y in enumerate(pos.get(cid, [])):
            y.setInitialValue(1 if rank.get(cid) == m else 0)
    return True
