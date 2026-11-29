# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""Score a recommended order as a policy, by simulation.

The search books a fixed calendar: every trial takes its planned length and the Senate time of a
case is held even if the House vote fails. Here each draw walks the order through time instead:

- trial lengths are drawn from each case's ``senate_days_range`` (triangular);
- a case whose House vote fails holds no trial, so later trials move up;
- a trial that no longer fits its deadline or the end of the Congress is not held;
- each held trial's chance moves on the logit scale with fatigue (trials held earlier in the same
  draw), ``momentum.conviction`` and ``momentum.acquittal`` (earlier outcomes in the same draw)
  and ``momentum.per_month`` (months from the start to the trial), applied as in the plan to
  the overall chance of removal;
- a case that holds no trial excludes nothing, and a case ``after`` it waits for its House vote.

Outcomes keep the correlation of the joint simulation: one shared party-swing stream across
scenario cases. Each case's draw is reduced to a House result and a uniform ``u``: at the base
chance q (P(removal | impeached)) the case is removed exactly when the joint simulation removed
it, and a shifted chance moves the cut-off for ``u``. With fixed lengths, every House vote passing
and no momentum, the simulated mean equals the plan's expected removals up to sampling noise.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING

import numpy as np
import numpy.typing as npt
from pydantic import BaseModel

from .deterministic import default_path
from .members import logit, sigmoid
from .paths import path_for
from .simulate import run_raw_articles

if TYPE_CHECKING:
    from .model import Portfolio
    from .portfolio import Ctx, Loaded

DAYS_PER_MONTH = 365.25 / 12


class CasePolicy(BaseModel):
    id: str
    p_house: float  # the House impeaches
    p_tried: float  # the trial is held
    p_late: float  # impeached, but the trial no longer fits its deadline or the Congress
    p_removed: float
    # Percentiles of the trial's last day over the draws in which it is held.
    trial_end_p10: dt.date | None = None
    trial_end_p50: dt.date | None = None
    trial_end_p90: dt.date | None = None


class PolicyResult(BaseModel):
    order: list[str]
    draws: int
    expected_removals: float
    sd: float
    probabilities: list[float]  # P(k removals), k = 0, 1, ...
    cases: list[CasePolicy]
    notes: list[str] = []


def policy_inputs(pf: Portfolio, ids: Iterable[str] | None = None) -> bool:
    """Whether ``pf`` (or the candidates ``ids`` of it) uses what only the policy models."""
    keep = None if ids is None else set(ids)
    return not pf.momentum.is_default() or any(
        c.senate_days_range is not None or c.p_house is not None
        for c in pf.candidates
        if keep is None or c.id in keep
    )


def needs_policy(pf: Portfolio, order: Iterable[str]) -> bool:
    """Whether the recommended ``order`` has anything only the policy simulation models."""
    return pf.policy_draws > 0 and policy_inputs(pf, order)


def off_note(pf: Portfolio) -> str | None:
    """A note when ``pf`` sets what only the policy uses but turns the policy off."""
    if pf.policy_draws == 0 and policy_inputs(pf):
        return (
            "policy_draws is 0, so senate_days_range, p_house and momentum have no effect; "
            "the plan uses senate_days"
        )
    return None


def unsupported(ctx: Ctx) -> str | None:
    from .portfolio import has_succession

    if has_succession(ctx):
        return "succession rules are not simulated as a policy yet"
    if ctx.dates:
        return "roster changes are not simulated as a policy yet"
    return None


def _shifted(q: float, s: float) -> float:
    if q <= 0.0 or q >= 1.0 or s == 0.0:
        return q
    return sigmoid(logit(q) + s)


Base = tuple[npt.NDArray[np.bool_], float, float, npt.NDArray[np.float64]]


def _conditional(ph: float, q: float, s: float) -> float:
    """P(removal | impeached) after a logit shift ``s`` of the overall chance ``ph * q``.

    The plan applies fatigue to the overall chance of removal, so the policy does too; the
    House chance is unchanged and the result is capped at 1.
    """
    if s == 0.0 or ph <= 0.0:
        return q
    return min(1.0, _shifted(ph * q, s) / ph)


def _base_draws(
    loaded: Loaded, ctx: Ctx, order: tuple[str, ...], draws: int, rng: np.random.Generator
) -> dict[str, Base]:
    """Per case: House passes per draw, P(impeached), q = P(removal | impeached), and ``u``.

    A scenario case's run is shifted to the plan's P0 the way ``removals_dist`` does, so the
    policy starts from the same chance of removal as the plan.
    """
    from .portfolio import _match_shift

    pf = loaded.pf
    shared: dict[tuple[str, str], npt.NDArray[np.float64]] = {}
    for cid in order:
        prep = loaded.preps.get(cid)
        if prep is None:
            continue
        for ch, body in prep.comp.bodies.items():
            for m in body.roster:
                shared.setdefault((ch, m.bloc), rng.standard_normal(draws))
    out: dict[str, Base] = {}
    for i, cid in enumerate(order):
        c = ctx.cands[cid]
        prep = loaded.preps.get(cid)
        if prep is None:
            ph = 1.0 if c.p_house is None else c.p_house
            house = rng.random(draws) < ph
            q = ctx.p0[cid] / ph if ph > 0 else 0.0
            out[cid] = (house, ph, min(1.0, q), rng.random(draws))
            continue
        arts = [c.article] if c.article is not None else list(prep.scenario.articles)
        path = path_for(prep.rules, prep.scenario, default_path(prep))
        shift = _match_shift(prep, c.article, ctx.p0[cid], draws)
        raws = run_raw_articles(
            prep, arts, path, draws, pf.seed + 2000 + i, prep.scenario.rho, shift, shared
        )
        house = np.zeros(draws, dtype=bool)
        removed = np.zeros(draws, dtype=bool)
        for raw in raws.values():
            req = raw.stages[: raw.n_required]
            hk = [k for k, st in enumerate(req) if st.chamber == "house"]
            house |= np.all(raw.passed[hk], axis=0) if hk else np.ones(draws, dtype=bool)
            removed |= raw.complete
        n_house = int(house.sum())
        q = float(removed.sum()) / n_house if n_house else 0.0
        v = rng.random(draws)
        # Removed draws sit below q and the others above it, so u < q reproduces the simulation.
        u = np.where(removed, v * q, q + v * (1.0 - q))
        out[cid] = (house, n_house / draws, q, u)
    return out


def simulate_policy(loaded: Loaded, ctx: Ctx, order: tuple[str, ...]) -> PolicyResult:
    from .portfolio import excluded_pair, initial_state, place, place_house

    pf = loaded.pf
    draws = pf.policy_draws
    rng = np.random.Generator(np.random.PCG64([pf.seed, 7]))
    base = _base_draws(loaded, ctx, order, draws, rng)
    lengths: dict[str, npt.NDArray[np.int64]] = {}
    for cid in order:
        c = ctx.cands[cid]
        r = c.senate_days_range
        if r is None or r.low == r.high:
            lengths[cid] = np.full(draws, c.senate_days if r is None else r.low, dtype=np.int64)
        else:
            x = rng.triangular(r.low, r.mode, r.high, draws)
            lengths[cid] = np.clip(np.rint(x), r.low, r.high).astype(np.int64)
    mo = pf.momentum
    until = mo.until
    counts = np.zeros(draws, dtype=np.float64)
    n_house = dict.fromkeys(order, 0)
    n_tried = dict.fromkeys(order, 0)
    n_late = dict.fromkeys(order, 0)
    n_removed = dict.fromkeys(order, 0)
    ends: dict[str, list[int]] = {cid: [] for cid in order}
    for j in range(draws):
        st = initial_state(ctx)
        done: list[str] = []
        held = convictions = acquittals = 0
        for cid in order:
            if any(excluded_pair(ctx, cid, o) for o in done):
                continue
            house = place_house(ctx, cid, st)
            if house is None:
                continue
            passed, ph, q, u = base[cid]
            got = None
            if passed[j]:
                n_house[cid] += 1
                got = place(ctx, cid, st, held, senate_days=int(lengths[cid][j]), house=house)
                if got is None:
                    n_late[cid] += 1
            if got is None:
                # No trial: the House lanes move on, and a case ``after`` this one waits only
                # for its House vote. It excludes nothing, as in the plan.
                st = replace(st, house_free=house[2], trial_end=st.trial_end + ((cid, house[1]),))
                continue
            slot, st = got
            done.append(cid)
            n_tried[cid] += 1
            ends[cid].append(slot.trial_end.toordinal())
            shift = -ctx.delta * held + mo.conviction * convictions + mo.acquittal * acquittals
            if mo.per_month:
                day = slot.trial_start if until is None else min(slot.trial_start, until)
                shift += mo.per_month * max(0, (day - pf.start).days) / DAYS_PER_MONTH
            held += 1
            if u[j] < _conditional(ph, q, shift):
                convictions += 1
                n_removed[cid] += 1
                counts[j] += ctx.cands[cid].weight
            else:
                acquittals += 1
    cases = []
    for cid in order:
        e = ends[cid]
        pct = (
            [dt.date.fromordinal(int(round(x))) for x in np.percentile(e, [10, 50, 90])]
            if e
            else [None, None, None]
        )
        cases.append(
            CasePolicy(
                id=cid,
                p_house=n_house[cid] / draws,
                p_tried=n_tried[cid] / draws,
                p_late=n_late[cid] / draws,
                p_removed=n_removed[cid] / draws,
                trial_end_p10=pct[0],
                trial_end_p50=pct[1],
                trial_end_p90=pct[2],
            )
        )
    whole = np.rint(counts).astype(np.int64)
    freq = np.bincount(whole, minlength=int(whole.max()) + 1) / draws
    notes = [
        "trials held only when the House impeaches; later trials move up when one is not held",
        "one shared party-swing stream across scenario cases",
    ]
    if any(ctx.cands[c].senate_days_range is not None for c in order):
        notes.append("trial lengths drawn from senate_days_range (triangular)")
    if any(ctx.cands[c].weight != 1.0 for c in order):
        notes.append("the removals distribution rounds weighted counts to whole numbers")
    return PolicyResult(
        order=list(order),
        draws=draws,
        expected_removals=float(counts.mean()),
        sd=float(counts.std()),
        probabilities=[float(x) for x in freq],
        cases=cases,
        notes=notes,
    )
