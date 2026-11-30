# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""Schedule a user-supplied portfolio of candidates to maximize expected removals.

The House works on up to ``house_concurrency`` cases at once. The Senate holds one trial at a
time. Time is counted conservatively in whole working days, and each phase starts the working
day after the previous one ends. The objective is E[removals] = sum of w_i * P_i over the
candidates that finish by their deadline.
"""

from __future__ import annotations

import bisect
import datetime as dt
import itertools
import math
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
from pydantic import BaseModel

from . import contract
from .deterministic import default_path, evaluate_article
from .loader import load_portfolio, resolve
from .members import logit, sigmoid
from .model import (
    EPS,
    Body,
    Chamber,
    ChamberCalendar,
    Composition,
    Member,
    Portfolio,
    PortfolioCandidate,
    RosterChange,
    SenateFloor,
)
from .paths import path_for
from .policy import PolicyPlan, PolicyResult, choose_by_policy, needs_policy
from .policy import unsupported as policy_unsupported
from .prepare import Prepared, load_parts, prepare, prepare_objects
from .results import DeterministicArticle, SimArticle
from .simulate import (
    any_complete,
    p_any_complete,
    p_complete,
    run_raw_articles,
    simulate_article,
    summarize_raw,
)
from .tornado import Tornado, tornado

FAR = dt.date(9999, 12, 31)
MAX_BRANCH_TRIGGERS = 3
ADAPTIVE_REORDER = 6  # re-order a branch exhaustively when at most this many cases remain
EXHAUSTIVE_SUCCESSION = 7
RESCORE_TOP = 2000
SENS_DELTAS = (-0.2, 0.0, 0.2, 0.5)
SENS_SCALES = (0.75, 1.25)


class PortfolioError(Exception):
    pass


def _fatigued(p0: float, delta: float, m: int) -> float:
    if p0 <= 0.0 or p0 >= 1.0 or delta == 0.0 or m == 0:
        return p0
    return sigmoid(logit(p0) - delta * m)


def floor_mode(pf: Portfolio) -> bool:
    """Whether the Senate floor is shared: anything but one full-day trial at a time."""
    f = pf.senate
    # trial_share <= floor_capacity, so a reduced floor always means a share below one day.
    return (
        f.trial_share < 1.0 - EPS
        or f.max_concurrent_trials > 1
        or bool(f.reserved)
        or f.committee_capacity is not None
    )


def senate_settings_used(pf: Portfolio) -> bool:
    """Whether any Senate floor or procedure setting differs from the simple model."""
    return not pf.senate.is_default() or any(
        c.transmittal_days or c.pretrial_days for c in pf.candidates
    )


MILLI = 1000


class Floor:
    """Per-day Senate floor share left after reserved business, in thousandths."""

    def __init__(self, pf: Portfolio) -> None:
        f = pf.senate
        self.capacity = round(f.floor_capacity * MILLI)
        self.share = round(f.trial_share * MILLI)
        self.max_trials = f.max_concurrent_trials
        self.committee_cap = f.committee_capacity
        self.reserved: list[tuple[int, int, int]] = [
            (r.start.toordinal(), r.end.toordinal(), round(r.share * MILLI)) for r in f.reserved
        ]

    def reserved_on(self, day: int) -> int:
        return sum(sh for a, b, sh in self.reserved if a <= day <= b)


# --------------------------------------------------------------------- calendars


class WorkCalendar:
    """Working days for one chamber between start and an horizon."""

    def __init__(
        self,
        cal: ChamberCalendar,
        start: dt.date,
        horizon: dt.date,
        extra_weekdays: tuple[int, ...] = (),
    ) -> None:
        wd = set(cal.weekdays) | set(extra_weekdays)
        days: list[int] = []
        d = start
        while d <= horizon:
            if d.weekday() in wd and not any(a <= d <= b for a, b in cal.recess):
                days.append(d.toordinal())
            d += dt.timedelta(days=1)
        self.days = days

    def nth_from(self, start: dt.date, n: int) -> dt.date:
        """Date of the n-th working day on or after ``start`` (n >= 1)."""
        if n <= 0:
            return start - dt.timedelta(days=1)
        i = bisect.bisect_left(self.days, start.toordinal()) + n - 1
        return dt.date.fromordinal(self.days[i]) if i < len(self.days) else FAR


@dataclass(frozen=True)
class Calendars:
    house: WorkCalendar
    senate: WorkCalendar
    trial: WorkCalendar


def make_calendars(pf: Portfolio) -> Calendars:
    horizon = max(pf.deadline, pf.start) + dt.timedelta(days=3 * 365)
    sat = (5,) if pf.calendar.trial_saturdays else ()
    return Calendars(
        WorkCalendar(pf.calendar.house, pf.start, horizon),
        WorkCalendar(pf.calendar.senate, pf.start, horizon),
        WorkCalendar(pf.calendar.senate, pf.start, horizon, sat),
    )


# ----------------------------------------------------------------- roster epochs


def change_dates(pf: Portfolio) -> tuple[dt.date, ...]:
    """Distinct roster-change dates, sorted. Epoch e > 0 starts on ``change_dates[e - 1]``."""
    return tuple(sorted({rc.date for rc in pf.roster_changes}))


def epoch_of(dates: tuple[dt.date, ...], day: dt.date) -> int:
    """Roster epoch in force on ``day``: the number of change dates on or before it."""
    return bisect.bisect_right(dates, day)


def apply_changes(comp: Composition, changes: list[RosterChange], who: str) -> Composition:
    """``comp`` after ``changes``, applied in order (vacate before seat within one change)."""
    seats: dict[Chamber, tuple[list[Member], int, int]] = {
        ch: (list(b.roster), b.seats, b.vacancies) for ch, b in comp.bodies.items()
    }
    for rc in changes:
        where = f"{who}: roster change on {rc.date}"
        if rc.chamber not in seats:
            raise PortfolioError(f"{where}: composition {comp.name} has no {rc.chamber}")
        members, n, vac = seats[rc.chamber]
        if rc.vacate is not None:
            idx = [i for i, m in enumerate(members) if m.id == rc.vacate]
            if not idx:
                raise PortfolioError(
                    f"{where}: {rc.vacate} does not hold a {rc.chamber} seat in {comp.name}"
                )
            members.pop(idx[0])
            vac += 1
        if rc.seat is not None:
            if any(m.id == rc.seat.id for m in members):
                raise PortfolioError(f"{where}: {rc.seat.id} already holds a {rc.chamber} seat")
            if vac == 0:
                raise PortfolioError(f"{where}: no vacant {rc.chamber} seat for {rc.seat.id}")
            members.append(rc.seat)
            vac -= 1
        seats[rc.chamber] = (members, n, vac)
    as_of = max((rc.date for rc in changes), default=comp.as_of)
    return Composition(
        schema_version=1,
        name=f"{comp.name} (roster changes to {as_of})" if changes else comp.name,
        as_of=as_of,
        bodies={ch: Body(seats=n, vacancies=v, members=ms) for ch, (ms, n, v) in seats.items()},
    )


def has_house_changes(pf: Portfolio) -> bool:
    return any(rc.chamber == "house" for rc in pf.roster_changes)


def roster_pairs(pf: Portfolio) -> list[tuple[int, int]]:
    """The (House epoch, Senate epoch) pairs a case can meet, other than (0, 0).

    A case's House gates use the House roster in force on its House vote (the House phase's last
    day) and its Senate gates the Senate roster in force when its trial starts. The vote comes
    first, so the House epoch is never the later one. Without House changes the House epoch is
    always 0.
    """
    n = len(change_dates(pf))
    if not has_house_changes(pf):
        return [(0, e) for e in range(1, n + 1)]
    return [(h, e) for e in range(n + 1) for h in range(e + 1) if (h, e) != (0, 0)]


def pair_index(n_dates: int, house_epoch: int, epoch: int) -> int:
    """Where P0 for a roster pair sits in a flattened row of ``(n_dates + 1) ** 2`` values."""
    return house_epoch * (n_dates + 1) + epoch


def roster_preps(pf: Portfolio, scenario: str | Path, who: str) -> dict[tuple[int, int], Prepared]:
    """The scenario prepared against each roster pair of :func:`roster_pairs`.

    House changes up to the House epoch and Senate changes up to the Senate epoch are applied to
    the raw composition before preparation, so a defection prior (if any) is applied to each
    roster the same way; a new member without an alignment record keeps their party prior.
    """
    rules, comp, scen, align = load_parts(scenario)
    ordered = sorted(pf.roster_changes, key=lambda rc: rc.date)
    dates = change_dates(pf)
    cache: dict[tuple[int, ...], Prepared] = {}
    out: dict[tuple[int, int], Prepared] = {}
    for h, e in roster_pairs(pf):
        keep: list[int] = []
        for i, rc in enumerate(ordered):
            upto = h if rc.chamber == "house" else e
            if upto > 0 and rc.date <= dates[upto - 1]:
                keep.append(i)
        key = tuple(keep)
        if key not in cache:
            changed = apply_changes(comp, [ordered[i] for i in keep], who)
            cache[key] = prepare_objects(rules, changed, scen, align, str(scenario))
        out[(h, e)] = cache[key]
    return out


def roster_label(dates: tuple[dt.date, ...] | list[dt.date], house_epoch: int, epoch: int) -> str:
    """Words for a slot's roster pair, or "" for the scenario's own rosters."""
    parts = []
    if house_epoch:
        parts.append(f"House roster from {dates[house_epoch - 1]}")
    if epoch:
        parts.append(f"{'Senate roster' if house_epoch else 'roster'} from {dates[epoch - 1]}")
    return ", ".join(parts)


# ---------------------------------------------------------------------- schedule


@dataclass(frozen=True)
class LaneState:
    house_free: tuple[dt.date, ...]  # sorted
    # Earliest day the next trial may start. Without a shared floor that is the day after the
    # last trial ends; with one (``floor_mode``) it is the last trial's first day, because trials
    # start in plan order but may overlap where the floor has room.
    senate_free: dt.date
    trial_end: tuple[tuple[str, dt.date], ...] = ()
    # Shared floor only: (day ordinal, share used in thousandths, trials sitting) for each day a
    # trial sits, sorted by day; and (day ordinal, committees sitting) for Rule XI committees.
    floor: tuple[tuple[int, int, int], ...] = ()
    committees: tuple[tuple[int, int], ...] = ()

    def end_of(self, cid: str) -> dt.date | None:
        for k, v in self.trial_end:
            if k == cid:
                return v
        return None


class Slot(BaseModel):
    id: str
    house_start: dt.date
    house_end: dt.date
    trial_start: dt.date
    trial_end: dt.date
    p0: float
    p: float
    weight: float
    attempt: int
    epoch: int = 0  # roster epoch of the trial's first day (0 = the scenario's own roster)
    # Roster epoch of the House vote (the House phase's last day); always 0 without House changes.
    house_epoch: int = 0
    # Report contract (filled by ``contract.annotate`` on reported plans; None elsewhere).
    house_lane: int | None = None  # 1-based
    house_days: int | None = None  # House session days from house_start to house_end
    house_start_reason: contract.HouseReason | None = None
    house_start_after: str | None = None  # the case that freed the lane, or the dependency
    ready: dt.date | None = None  # first day the Senate could take the case up
    committee_start: dt.date | None = None
    committee_end: dt.date | None = None
    trial_start_reason: contract.TrialReason | None = None
    trial_start_after: str | None = None  # the case whose trial held the floor
    wait_trial_days: int | None = None  # trial days spent waiting for the floor
    trial_days: int | None = None  # trial days from trial_start to trial_end
    slack_days: int | None = None  # trial days from the verdict to the case's deadline
    # Shared floor only: the days the trial actually sat (it skips days without room).
    sat_days: int | None = None


@dataclass
class Ctx:
    pf: Portfolio
    cands: dict[str, PortfolioCandidate]
    p0: dict[str, float]
    cals: Calendars
    delta: float
    scale: float = 1.0
    eligible: list[str] = field(default_factory=list)
    # P0 per roster epoch (index 0 = no change yet); candidates not listed use ``p0`` throughout.
    # With House changes a row holds one P0 per (House epoch, Senate epoch) pair, flattened (see
    # ``pair_index``).
    p0e: dict[str, tuple[float, ...]] = field(default_factory=dict)
    dates: tuple[dt.date, ...] = ()
    house_changes: bool = False
    floor: Floor | None = None  # set when the Senate floor is shared (``floor_mode``)

    def p0_of(self, cid: str, house_epoch: int, epoch: int) -> float:
        row = self.p0e.get(cid)
        if not row:
            return self.p0[cid]
        if self.house_changes:
            return row[pair_index(len(self.dates), house_epoch, epoch)]
        return row[epoch]

    def p0_at(self, cid: str, vote: dt.date, day: dt.date) -> tuple[int, int, float]:
        """(House epoch, epoch, P0) for ``cid`` with its House vote on ``vote`` and its trial
        starting on ``day``."""
        e = epoch_of(self.dates, day)
        h = epoch_of(self.dates, vote) if self.house_changes else 0
        return h, e, self.p0_of(cid, h, e)

    def pairs_from(self, from_epoch: int = 0, from_house: int = 0) -> list[tuple[int, int]]:
        """Roster pairs (House epoch, epoch) no earlier than the given epochs, in order."""
        n = len(self.dates)
        if not self.house_changes:
            return [(0, e) for e in range(from_epoch, n + 1)]
        return [(h, e) for e in range(from_epoch, n + 1) for h in range(from_house, e + 1)]

    def p0_range(self, cid: str, from_epoch: int = 0, from_house: int = 0) -> tuple[float, float]:
        """Lowest and highest P0 of ``cid`` over roster pairs from the given epochs on."""
        if not self.p0e.get(cid):
            return self.p0[cid], self.p0[cid]
        vals = [self.p0_of(cid, h, e) for h, e in self.pairs_from(from_epoch, from_house)]
        return min(vals), max(vals)

    def days(self, n: int) -> int:
        return max(1, math.ceil(n * self.scale)) if n > 0 else 0

    def deadline(self, c: PortfolioCandidate) -> dt.date:
        own = c.deadline or FAR
        return own if self.pf.trial_carryover else min(own, self.pf.deadline)

    def trial_limit(self, c: PortfolioCandidate) -> dt.date:
        """Last day ``c``'s trial may sit: its deadline, and before the Congress ends."""
        end = self.pf.senate.congress_end
        own = self.deadline(c)
        return own if end is None else min(own, end - dt.timedelta(days=1))


def place_house(
    ctx: Ctx, cid: str, st: LaneState, not_before: dt.date | None = None
) -> tuple[dt.date, dt.date, tuple[dt.date, ...]] | None:
    """House phase only: (start, end, new sorted lane free dates), or None if it cannot fit."""
    c = ctx.cands[cid]
    earliest = max(ctx.pf.start, c.release or ctx.pf.start, not_before or ctx.pf.start)
    for dep in c.after:
        end = st.end_of(dep)
        if end is None:
            return None
        earliest = max(earliest, end + dt.timedelta(days=1))
    lanes = list(st.house_free)
    lane = min(range(len(lanes)), key=lambda i: (max(lanes[i], earliest), i))
    h_start = max(lanes[lane], earliest)
    h_end = ctx.cals.house.nth_from(h_start, ctx.days(c.house_days))
    if h_end >= FAR or h_end > ctx.pf.deadline:
        return None
    lanes[lane] = h_end + dt.timedelta(days=1)
    return h_start, h_end, tuple(sorted(lanes))


def senate_ready(ctx: Ctx, c: PortfolioCandidate, h_end: dt.date) -> dt.date:
    """First day the Senate can take up ``c`` after its House vote on ``h_end``.

    The House holds the articles ``transmittal_days`` calendar days, then the Senate spends
    ``pretrial_days`` of its own working days on summons, answer and organizing. Pretrial days
    scale with the duration sensitivity like trial days; transmittal is the House's choice of
    date and does not. ``FAR`` when that runs past the calendar.
    """
    if h_end.toordinal() + 1 + c.transmittal_days >= FAR.toordinal():
        return FAR
    ready = h_end + dt.timedelta(days=1 + c.transmittal_days)
    if c.pretrial_days:
        end = ctx.cals.senate.nth_from(ready, ctx.days(c.pretrial_days))
        if end >= FAR:
            return FAR
        ready = end + dt.timedelta(days=1)
    return ready


def _book_committee(
    ctx: Ctx, st: LaneState, ready: dt.date, n: int
) -> tuple[dt.date, dt.date, tuple[tuple[int, int], ...]] | None:
    """Earliest run of ``n`` Senate working days from ``ready`` with a committee slot free."""
    cal = ctx.cals.senate
    cap = ctx.floor.committee_cap if ctx.floor is not None else None
    if cap is None:
        end = cal.nth_from(ready, n)
        return (ready, end, st.committees) if end < FAR else None
    used = dict(st.committees)
    i = bisect.bisect_left(cal.days, ready.toordinal())
    while i + n <= len(cal.days):
        run = cal.days[i : i + n]
        busy = next((k for k, d in enumerate(run) if used.get(d, 0) >= cap), None)
        if busy is None:
            for d in run:
                used[d] = used.get(d, 0) + 1
            start, end = dt.date.fromordinal(run[0]), dt.date.fromordinal(run[-1])
            return start, end, tuple(sorted(used.items()))
        i += busy + 1
    return None


def _book_trial(
    ctx: Ctx, st: LaneState, earliest: dt.date, n: int, limit: dt.date
) -> tuple[dt.date, dt.date, tuple[tuple[int, int, int], ...], int] | None:
    """Sit a trial of ``n`` full-day equivalents from ``earliest`` on a shared floor.

    The trial sits on each trial day with room for ``trial_share`` and for one more trial, and
    skips days without room. It needs ``ceil(n / trial_share)`` sitting days. Returns its first
    and last sitting day and the new floor usage, or None if it cannot finish by ``limit``.
    """
    fl = ctx.floor
    assert fl is not None
    need = math.ceil(n * MILLI / fl.share)
    used = {d: (sh, k) for d, sh, k in st.floor}
    cal = ctx.cals.trial
    i = bisect.bisect_left(cal.days, earliest.toordinal())
    sat: list[int] = []
    last = limit.toordinal()
    while len(sat) < need and i < len(cal.days) and cal.days[i] <= last:
        d = cal.days[i]
        sh, k = used.get(d, (0, 0))
        if k < fl.max_trials and fl.reserved_on(d) + sh + fl.share <= fl.capacity:
            sat.append(d)
        i += 1
    if len(sat) < need:
        return None
    for d in sat:
        sh, k = used.get(d, (0, 0))
        used[d] = (sh + fl.share, k + 1)
    floor = tuple(sorted((d, sh, k) for d, (sh, k) in used.items()))
    return dt.date.fromordinal(sat[0]), dt.date.fromordinal(sat[-1]), floor, len(sat)


def _first_room(ctx: Ctx, st: LaneState, day: dt.date) -> dt.date:
    """Earliest day from ``day`` after which the floor has room, for a case with no floor days.

    That is ``day`` itself, or the day after the last trial day without room that comes before
    the first trial day with room, as the simple model waits for the last trial to end.
    """
    fl = ctx.floor
    assert fl is not None
    used = {d: (sh, k) for d, sh, k in st.floor}
    trial_days = ctx.cals.trial.days
    i = bisect.bisect_left(trial_days, day.toordinal())
    blocked: int | None = None
    while i < len(trial_days):
        d = trial_days[i]
        sh, k = used.get(d, (0, 0))
        if k < fl.max_trials and fl.reserved_on(d) + sh + fl.share <= fl.capacity:
            break
        blocked = d
        i += 1
    if blocked is None:
        return day
    return dt.date.fromordinal(blocked + 1)


def place(
    ctx: Ctx,
    cid: str,
    st: LaneState,
    attempt: int,
    not_before: dt.date | None = None,
    senate_days: int | None = None,
    house: tuple[dt.date, dt.date, tuple[dt.date, ...]] | None = None,
) -> tuple[Slot, LaneState] | None:
    """Schedule candidate ``cid`` after everything in ``st``; None if it misses its deadline.

    ``not_before`` is the earliest day its House work may start (used when a plan is revised
    after a verdict). ``senate_days`` replaces the candidate's trial (or committee) length, and
    ``house`` a House phase already placed with ``place_house``; the policy simulation uses both.
    """
    c = ctx.cands[cid]
    if senate_days is not None and senate_days != c.senate_days:
        c = c.model_copy(update={"senate_days": senate_days})
    if house is None:
        house = place_house(ctx, cid, st, not_before)
    if house is None:
        return None
    h_start, h_end, lanes = house
    ready = senate_ready(ctx, c, h_end)
    limit = ctx.trial_limit(c)
    if ready > limit:
        return None
    committees = st.committees
    floor = st.floor
    com: tuple[dt.date, dt.date] | None = None
    sat_days: int | None = None
    if ctx.floor is None:
        if c.senate_committee:
            com_end = ctx.cals.senate.nth_from(ready, ctx.days(c.senate_days))
            com = (ready, com_end)
            t_start = max(com_end + dt.timedelta(days=1), st.senate_free)
            t_end = (
                ctx.cals.trial.nth_from(t_start, c.committee_floor_days)
                if c.committee_floor_days
                else max(com_end, t_start - dt.timedelta(days=1))
            )
        else:
            t_start = max(ready, st.senate_free)
            t_end = ctx.cals.trial.nth_from(t_start, ctx.days(c.senate_days))
        if t_end >= FAR or t_end > limit:
            return None
        nxt = t_end + dt.timedelta(days=1)
    else:
        floor_from = ready
        n_floor = ctx.days(c.senate_days)
        if c.senate_committee:
            booked = _book_committee(ctx, st, ready, ctx.days(c.senate_days))
            if booked is None:
                return None
            com = booked[:2]
            committees = booked[2]
            floor_from = com[1] + dt.timedelta(days=1)
            n_floor = c.committee_floor_days
        earliest = max(floor_from, st.senate_free)
        if n_floor:
            sat = _book_trial(ctx, st, earliest, n_floor, limit)
            if sat is None:
                return None
            t_start, t_end, floor, sat_days = sat
        else:  # holds no floor time, but waits until the floor has room, as without sharing
            sat_days = 0
            t_start = _first_room(ctx, st, earliest)
            t_end = max(floor_from - dt.timedelta(days=1), t_start - dt.timedelta(days=1))
        if t_end >= FAR or t_end > limit:
            return None
        nxt = t_start
    house_epoch, epoch, p0 = ctx.p0_at(cid, h_end, t_start)
    slot = Slot(
        id=cid,
        house_start=h_start,
        house_end=h_end,
        trial_start=t_start,
        trial_end=t_end,
        p0=p0,
        p=_fatigued(p0, ctx.delta, attempt),
        weight=c.weight,
        attempt=attempt,
        epoch=epoch,
        house_epoch=house_epoch,
        ready=ready,
        committee_start=com[0] if com else None,
        committee_end=com[1] if com else None,
        sat_days=sat_days,
    )
    new = LaneState(lanes, nxt, st.trial_end + ((cid, t_end),), floor, committees)
    return slot, new


def initial_state(ctx: Ctx) -> LaneState:
    return LaneState(tuple([ctx.pf.start] * ctx.pf.house_concurrency), ctx.pf.start)


def excluded_pair(ctx: Ctx, a: str, b: str) -> bool:
    return b in ctx.cands[a].excludes or a in ctx.cands[b].excludes


# ------------------------------------------------------------------------ search


@dataclass(frozen=True)
class Plan:
    order: tuple[str, ...]
    slots: tuple[Slot, ...]
    value: float
    state: LaneState


def _dominates(a: Plan, b: Plan, watched: frozenset[str], slack: float = 0.0) -> bool:
    """True if ``a`` is at least as good as ``b`` for every possible continuation.

    Both plans cover the same subset, so future feasibility depends only on when the House lanes
    and the Senate free up, and on the trial ends that a still-unscheduled candidate's ``after``
    can read (``watched``). Other trial ends cannot affect anything that follows. With roster
    changes a later trial's P also depends on its start date: ``a``'s earlier lanes can put a
    continuation in a worse epoch than ``b``'s, so ``a`` must lead by ``slack``, the most that
    epoch differences could give back (see ``_slack``).
    """
    if a.state == b.state:
        return a.value >= b.value - 1e-12
    if a.value < b.value + slack - 1e-12 or a.state.senate_free > b.state.senate_free:
        return False
    if any(x > y for x, y in zip(a.state.house_free, b.state.house_free, strict=True)):
        return False
    if not _uses_within(a.state.floor, b.state.floor) or not _uses_within(
        a.state.committees, b.state.committees
    ):
        return False
    if not watched:
        return True
    ea, eb = dict(a.state.trial_end), dict(b.state.trial_end)
    return all(ea[k] <= eb[k] for k in watched if k in ea)


def _uses_within(a: tuple[tuple[int, ...], ...], b: tuple[tuple[int, ...], ...]) -> bool:
    """Whether usage ``a`` is no more than ``b`` on every day (both sorted by day)."""
    if not a:
        return True
    bd = {row[0]: row[1:] for row in b}
    for row in a:
        other = bd.get(row[0])
        if other is None or any(x > y for x, y in zip(row[1:], other, strict=True)):
            return False
    return True


def _watched(ctx: Ctx, subset: frozenset[str]) -> frozenset[str]:
    """Scheduled candidates whose trial end some unscheduled candidate depends on."""
    out: set[str] = set()
    for cid in ctx.eligible:
        if cid not in subset:
            out.update(d for d in ctx.cands[cid].after if d in subset)
    return frozenset(out)


def _slack(ctx: Ctx, subset: frozenset[str], from_epoch: int, from_house: int = 0) -> float:
    """Most a dominated plan's continuation can gain over the dominating plan's from epochs.

    The dominating plan ``a`` frees every lane no later than ``b``, so the same continuation run
    from ``a`` starts each trial no later than from ``b``: in epochs i <= j with
    i >= ``from_epoch`` (the epoch in which ``a`` frees the Senate). With House changes the same
    holds for each House vote, from ``from_house`` (the epoch in which ``a`` frees its first House
    lane) on, so a roster pair from ``a`` is no later in either chamber than the pair from ``b``.
    A candidate can therefore gain at most its largest rise in fatigued P from a pair to a later
    one, at whatever attempt number it runs. Zero without roster changes, once only one pair
    remains, or when P never rises.
    """
    if not ctx.dates or (from_epoch >= len(ctx.dates) and not ctx.house_changes):
        return 0.0
    left = ctx.pairs_from(from_epoch, from_house)
    first, last = len(subset), max(len(subset), len(ctx.eligible) - 1)
    total = 0.0
    for cid in ctx.eligible:
        row = ctx.p0e.get(cid)
        if cid in subset or row is None or any(excluded_pair(ctx, cid, o) for o in subset):
            continue
        vals = {q: ctx.p0_of(cid, *q) for q in left}
        pairs = [
            (vals[a], vals[b])
            for a in left
            for b in left
            if b != a and b[0] >= a[0] and b[1] >= a[1] and vals[b] > vals[a]
        ]
        if not pairs:
            continue
        # Fatigue keeps the order of P but not the size of a rise, so check every rising pair.
        gap = max(
            _fatigued(hi, ctx.delta, m) - _fatigued(lo, ctx.delta, m)
            for m in range(first, last + 1)
            for lo, hi in pairs
        )
        total += ctx.cands[cid].weight * gap
    return total


def _p_max(ctx: Ctx, cid: str, attempt: int) -> float:
    """Highest fatigued P this candidate can still reach from attempt number ``attempt`` on."""
    last = max(attempt, len(ctx.eligible) - 1)
    hi = ctx.p0_range(cid)[1]
    return max(_fatigued(hi, ctx.delta, attempt), _fatigued(hi, ctx.delta, last))


def _kth_best(found: list[Plan], k: int) -> float:
    vals = sorted({round(p.value, 12) for p in found}, reverse=True)
    return vals[k - 1] if len(vals) >= k else -math.inf


def search(ctx: Ctx, exhaustive: bool = False) -> list[Plan]:
    """Every reachable plan (exhaustive) or the non-dominated ones; best first.

    Every partial plan is itself a valid plan, so the k-th best value seen so far is a lower
    bound on what the reported top plans will be worth. A plan is not extended when its value plus
    an optimistic bound on what could still be added cannot reach that (branch and bound).
    """
    root = Plan((), (), 0.0, initial_state(ctx))
    frontier = [root]
    found: list[Plan] = [root]
    use_beam = not exhaustive and len(ctx.eligible) > ctx.pf.exact_limit
    k = max(1, ctx.pf.top)
    slacks: dict[tuple[frozenset[str], int, int], float] = {}

    def slack(key: frozenset[str], o: Plan) -> float:
        e = epoch_of(ctx.dates, o.state.senate_free)
        h = epoch_of(ctx.dates, min(o.state.house_free)) if ctx.house_changes else 0
        if (key, e, h) not in slacks:
            slacks[(key, e, h)] = _slack(ctx, key, e, h)
        return slacks[(key, e, h)]

    while frontier:
        nxt: list[Plan] = []
        thresh = -math.inf if exhaustive else _kth_best(found, k)
        for pl in frontier:
            children: list[Plan] = []
            bound = 0.0
            for cid in ctx.eligible:
                if cid in pl.order or any(excluded_pair(ctx, cid, o) for o in pl.order):
                    continue
                got = place(ctx, cid, pl.state, len(pl.order))
                if got is None:
                    # A candidate that misses its deadline now never fits later; one waiting on
                    # an unscheduled dependency might, so count it optimistically.
                    if any(d not in pl.order for d in ctx.cands[cid].after):
                        bound += ctx.cands[cid].weight * _p_max(ctx, cid, len(pl.order))
                    continue
                slot, st = got
                bound += slot.weight * _p_max(ctx, cid, len(pl.order))
                children.append(
                    Plan(pl.order + (cid,), pl.slots + (slot,), pl.value + slot.weight * slot.p, st)
                )
            if not exhaustive and pl.value + bound < thresh - 1e-12:
                continue
            nxt += children
        if not exhaustive:
            groups: dict[frozenset[str], list[Plan]] = {}
            watch: dict[frozenset[str], frozenset[str]] = {}
            for pl in sorted(nxt, key=lambda p: -p.value):
                key = frozenset(pl.order)
                g = groups.setdefault(key, [])
                w = watch.setdefault(key, _watched(ctx, key))
                if not any(_dominates(o, pl, w, slack(key, o)) for o in g):
                    g.append(pl)
            nxt = [p for g in groups.values() for p in g]
            if use_beam:
                nxt = sorted(nxt, key=lambda p: -p.value)[: ctx.pf.beam]
        found += nxt
        frontier = nxt
    return sorted(found, key=_plan_key)


def _plan_key(p: Plan) -> tuple[float, int, int, tuple[str, ...]]:
    last = max((s.trial_end for s in p.slots), default=dt.date.min).toordinal()
    return (-round(p.value, 12), len(p.order), last, p.order)


def schedule_order(ctx: Ctx, order: tuple[str, ...]) -> Plan:
    """Re-schedule a fixed order, skipping candidates that no longer fit."""
    st = initial_state(ctx)
    slots: list[Slot] = []
    kept: list[str] = []
    value = 0.0
    for cid in order:
        if cid not in ctx.cands or any(excluded_pair(ctx, cid, o) for o in kept):
            continue
        got = place(ctx, cid, st, len(kept))
        if got is None:
            continue
        slot, st = got
        slots.append(slot)
        kept.append(cid)
        value += slot.weight * slot.p
    return Plan(tuple(kept), tuple(slots), value, st)


# -------------------------------------------------------------------- succession


class TreeNode(BaseModel):
    """One segment of a plan. ``tried`` lists the candidates whose trials run in it.

    A node whose ``at`` names a trigger branches after that trigger's verdict; ``(end)`` is a leaf.
    ``order`` is the order this segment works through its remaining candidates; on a branch it
    is the order re-optimized after the verdict, and ``reordered`` says whether it differs from
    the order the branch would otherwise have kept.
    """

    at: str
    p_removed: float
    removed: TreeNode | None = None
    not_removed: TreeNode | None = None
    value: float
    schedule: list[str]
    tried: list[str] = []
    tried_p: list[float] = []
    tried_epoch: list[int] = []
    tried_house_epoch: list[int] = []
    verdict: dt.date | None = None
    order: list[str] = []
    reordered: bool = False


def _dependents(ctx: Ctx, trigger: str, rest: list[str]) -> dict[str, str | None]:
    """Later candidates whose case changes if ``trigger`` (or its base case) is removed."""
    base = ctx.cands[trigger].variant_of or trigger
    out: dict[str, str | None] = {}
    for cid in rest:
        for s in ctx.cands[cid].succession:
            if s.on_removal_of in (trigger, base):
                out[cid] = s.becomes
    return out


@dataclass(frozen=True)
class _Item:
    cid: str
    not_before: dt.date | None = None
    sunk: bool = False  # House work already begun for a case that no longer exists
    committed: dt.date | None = None  # House start, when it began before the last verdict
    pin: dt.date | None = None  # House start a re-ordered branch must keep


class _Infeasible(Exception):
    """A re-ordered branch would move House work that had already started."""


def _later(a: dt.date | None, b: dt.date | None) -> dt.date | None:
    if a is None:
        return b
    if b is None:
        return a
    return max(a, b)


def _preview_starts(
    ctx: Ctx, items: list[_Item], st: LaneState, attempt: int, done: list[str]
) -> dict[str, dt.date]:
    """House start dates if ``items`` ran with no further branching."""
    out: dict[str, dt.date] = {}
    for it in items:
        if it.sunk:  # a cancelled case's House work still holds its lane, as in the real run
            house = place_house(ctx, it.cid, st, it.not_before)
            if house is not None:
                st = replace(st, house_free=house[2])
            continue
        if any(excluded_pair(ctx, it.cid, o) for o in done):
            continue
        got = place(ctx, it.cid, st, attempt, it.not_before)
        if got is None:
            continue
        slot, st = got
        out[it.cid] = slot.house_start
        done = done + [it.cid]
        attempt += 1
    return out


def _free_slots(items: list[_Item]) -> list[int]:
    """Positions of the cases whose House work has not started."""
    return [i for i, x in enumerate(items) if not x.sunk and x.committed is None]


def _reorderings(items: list[_Item]) -> list[list[_Item]]:
    """Every order a branch may re-plan to, in a canonical sequence.

    Committed and sunk items keep their positions and are pinned to their House start; the free
    (not yet started) items fill the other positions in every order. Returns no orders when fewer
    than two or more than ``ADAPTIVE_REORDER`` items are free.
    """
    free = _free_slots(items)
    if len(free) < 2 or len(free) > ADAPTIVE_REORDER:
        return []
    fixed = [replace(x, pin=x.committed) if x.committed else x for x in items]
    pool = sorted((items[i] for i in free), key=lambda x: (x.cid, x.not_before or dt.date.min))
    out = []
    for perm in itertools.permutations(pool):
        cand = list(fixed)
        for i, x in zip(free, perm, strict=True):
            cand[i] = x
        out.append(cand)
    return out


def evaluate_branching(
    ctx: Ctx,
    order: tuple[str, ...],
    adaptive: bool = True,
    cache: dict[object, object] | None = None,
) -> tuple[float, TreeNode]:
    """Expected value of a fixed order when a removal at a trigger's trial changes later cases.

    The plan is causal: the branches after a trigger may differ only in work that starts after
    the trigger's verdict. House work already begun on a dependent is kept as it was; if that
    dependent is cancelled, its House lane stays used through the end of its House phase. A
    variant (for example a successor now holding the office) needs fresh House time, starting the
    day after the verdict. Everything else that has not started is re-planned from that day.

    With ``adaptive`` (the default), each branch also re-optimizes the order of the candidates
    whose House work has not started, over every permutation when at most ``ADAPTIVE_REORDER``
    remain; every case whose House work has started stays in the branch with its House start
    (its Senate trial may move). ``cache`` may be shared between calls on the same ``ctx``
    (``best_with_succession`` does this); its keys include ``adaptive``.
    """
    memo: dict[object, object] = {} if cache is None else cache

    def best(
        items: list[_Item], st: LaneState, attempt: int, depth: int, done: list[str]
    ) -> tuple[float, TreeNode]:
        """The kept order, or the best re-ordering when it is strictly better."""
        kept: tuple[float, TreeNode] | None = None
        try:
            kept = run(items, st, attempt, depth, done)
        except _Infeasible:
            pass
        alt = best_reordering(items, st, attempt, depth, done) if adaptive else None
        if alt is not None and (kept is None or alt[0] > kept[0] + 1e-12):
            return alt[0], alt[1].model_copy(update={"reordered": True})
        if kept is None:
            raise _Infeasible
        return kept

    def best_reordering(
        items: list[_Item], st: LaneState, attempt: int, depth: int, done: list[str]
    ) -> tuple[float, TreeNode] | None:
        """Best feasible re-ordering of the free items (first in canonical order on ties).

        It depends only on which items are free, not on their order, so it is cached on that set.
        """
        free = set(_free_slots(items))
        shape = tuple(None if i in free else x for i, x in enumerate(items))
        key = (
            "reorder",
            adaptive,
            shape,
            frozenset(items[i] for i in free),
            st,
            attempt,
            depth,
            tuple(done),
        )
        if key not in memo:
            found: tuple[float, TreeNode] | None = None
            for cand in _reorderings(items):
                try:
                    v, t = run(cand, st, attempt, depth, done)
                except _Infeasible:
                    continue
                if found is None or v > found[0] + 1e-12:
                    found = (v, t)
            memo[key] = found
        return memo[key]  # type: ignore[return-value]

    def run(
        items: list[_Item], st: LaneState, attempt: int, depth: int, done: list[str]
    ) -> tuple[float, TreeNode]:
        key = ("run", adaptive, tuple(items), st, attempt, depth, tuple(done))
        if key in memo:
            hit = memo[key]
            if hit is None:
                raise _Infeasible
            return hit  # type: ignore[return-value]
        try:
            out = _run(items, st, attempt, depth, done)
        except _Infeasible:
            memo[key] = None
            raise
        memo[key] = out
        return out

    def _run(
        items: list[_Item], st: LaneState, attempt: int, depth: int, done: list[str]
    ) -> tuple[float, TreeNode]:
        value = 0.0
        planned = [x.cid for x in items if not x.sunk]
        sched: list[str] = []
        tried: list[str] = []
        tried_p: list[float] = []
        tried_epoch: list[int] = []
        tried_house: list[int] = []
        while items:
            it, items = items[0], items[1:]
            if it.sunk:
                house = place_house(ctx, it.cid, st, it.not_before)
                if it.pin is not None and (house is None or house[0] != it.pin):
                    raise _Infeasible
                if house is not None:
                    h_start, h_end, lanes = house
                    st = replace(st, house_free=lanes)
                    sched.append(f"{it.cid} House {h_start}..{h_end} (cancelled, time lost)")
                continue
            if any(excluded_pair(ctx, it.cid, o) for o in done):
                if it.pin is not None:  # started work cannot be dropped by a re-ordering
                    raise _Infeasible
                continue
            got = place(ctx, it.cid, st, attempt, it.not_before)
            if it.pin is not None and (got is None or got[0].house_start != it.pin):
                raise _Infeasible
            if got is None:
                continue
            slot, st = got
            done = done + [it.cid]
            tried.append(it.cid)
            tried_p.append(slot.p)
            tried_epoch.append(slot.epoch)
            tried_house.append(slot.house_epoch)
            value += slot.weight * slot.p
            sched.append(
                f"{it.cid} House {slot.house_start}..{slot.house_end}, "
                f"trial {slot.trial_start}..{slot.trial_end} p={slot.p:.3f}"
            )
            attempt += 1
            deps = _dependents(ctx, it.cid, [x.cid for x in items if not x.sunk])
            if not deps or depth >= MAX_BRANCH_TRIGGERS:
                continue
            verdict = slot.trial_end
            after = verdict + dt.timedelta(days=1)
            starts = _preview_starts(ctx, items, st, attempt, done)
            removed: list[_Item] = []
            kept: list[_Item] = []
            for x in items:
                if x.sunk:
                    removed.append(x)
                    kept.append(x)
                    continue
                began = starts.get(x.cid)
                if began is not None and began <= verdict:
                    fixed = replace(x, committed=began)
                    kept.append(fixed)
                    if x.cid not in deps:
                        removed.append(fixed)
                    else:
                        removed.append(replace(fixed, sunk=True))
                else:
                    free = replace(x, not_before=_later(x.not_before, after), committed=None)
                    kept.append(free)
                    if x.cid not in deps:
                        removed.append(free)
                if x.cid in deps and deps[x.cid] is not None:
                    removed.append(_Item(str(deps[x.cid]), _later(x.not_before, after)))
            vr, tr = best(removed, st, attempt, depth + 1, done)
            vk, tk = best(kept, st, attempt, depth + 1, done)
            node = TreeNode(
                at=it.cid,
                p_removed=slot.p,
                value=slot.p * vr + (1 - slot.p) * vk,
                removed=tr,
                not_removed=tk,
                schedule=sched,
                tried=tried,
                tried_p=tried_p,
                tried_epoch=tried_epoch,
                tried_house_epoch=tried_house,
                verdict=verdict,
                order=planned,
            )
            return value + node.value, node
        return value, TreeNode(
            at="(end)",
            p_removed=0.0,
            value=value,
            schedule=sched,
            tried=tried,
            tried_p=tried_p,
            tried_epoch=tried_epoch,
            tried_house_epoch=tried_house,
            order=planned,
        )

    return run([_Item(c) for c in order], initial_state(ctx), 0, 0, [])


def _tried(nd: TreeNode) -> list[tuple[str, float, int, int]]:
    """(case, P, epoch, House epoch) of each trial in a tree node."""
    house = nd.tried_house_epoch or [0] * len(nd.tried)
    return list(zip(nd.tried, nd.tried_p, nd.tried_epoch, house, strict=True))


def has_succession(ctx: Ctx) -> bool:
    return any(ctx.cands[c].succession for c in ctx.eligible)


def best_with_succession(
    ctx: Ctx, plans: list[Plan]
) -> tuple[tuple[str, ...], float, TreeNode | None]:
    if len(ctx.eligible) <= EXHAUSTIVE_SUCCESSION:
        orders: list[tuple[str, ...]] = []
        for r in range(1, len(ctx.eligible) + 1):
            orders += list(itertools.permutations(ctx.eligible, r))
    else:
        orders = [p.order for p in plans[:RESCORE_TOP]]
    best: tuple[tuple[str, ...], float, TreeNode | None] = ((), 0.0, None)
    cache: dict[object, object] = {}
    for o in orders:
        v, t = evaluate_branching(ctx, o, cache=cache)
        if v > best[1] + 1e-12:
            best = (o, v, t)
    return best


# ------------------------------------------------------------------------ result


REASON_TEXT = {
    "LOW_P": "Chance of removal is below p_floor.",
    "NO_FIT": "Cannot finish by its deadline.",
    "EXCLUDED": "Cannot run alongside a case in the plan.",
    "DEPENDENCY_DROPPED": "Depends on a case that is not in the plan.",
    "NOT_SELECTED": "Left out to maximize expected removals.",
}


def excluded_reason_text(reason: str) -> str:
    return REASON_TEXT.get(reason, "")


class Dropped(BaseModel):
    id: str
    reason: str
    detail: str
    # The numbers behind the reason (see ``contract.drop_numbers``); keys depend on ``reason``.
    numbers: dict[str, float | str | list[str] | None] = {}


class PlanOut(BaseModel):
    order: list[str]
    expected_removals: float
    slots: list[Slot]
    budget: list[contract.BudgetRow] = []


class SensRow(BaseModel):
    label: str
    best: float
    base_rescheduled: float
    regret: float
    fragile: bool
    # The recommended order re-scheduled under this row's setting (without succession branches).
    slots: list[Slot] = []
    # "sensitivity" (fatigue, durations), "setting" (lanes, Saturdays) or "order" (a swap of two
    # neighbours in the recommended order, where ``base_rescheduled`` is the swapped order's value).
    kind: str = "sensitivity"
    house_lanes: int | None = None  # set when the row changes the number of House lanes
    senate: SenateFloor | None = None  # set when the row changes the Senate floor settings
    order: list[str] = []  # the order that ``slots`` schedules, when it is not the recommended


class RemovalsDist(BaseModel):
    probabilities: list[float]
    mean: float
    sd: float
    independent_sd: float
    spread_ratio: float
    draws: int
    method: str
    notes: list[str]


class PortfolioResult(BaseModel):
    plans: list[PlanOut]
    dropped: list[Dropped]
    sensitivity: list[SensRow]
    fragile: bool
    succession_value: float | None = None
    succession_order: list[str] | None = None
    decision_tree: TreeNode | None = None
    removals_dist: RemovalsDist | None = None
    exhaustive: bool
    p0: dict[str, float]
    # With roster changes: the date each epoch after the first starts, and P0 per epoch. With House
    # changes each row holds one P0 per (House epoch, Senate epoch) pair, flattened: the value for
    # House epoch h and Senate epoch e is at h * (len(epochs) + 1) + e.
    epochs: list[dt.date] = []
    p0_epochs: dict[str, list[float]] = {}
    gate_paths: dict[str, SimArticle] = {}
    pivots: dict[str, DeterministicArticle] = {}
    labels: dict[str, str] = {}
    tornado: dict[str, Tornado] = {}
    # Report contract, version 2 (see ``contract.extend``). Version 1 reports lack these.
    schema_version: int = 1
    # Other settings the page can show: the recommended order under one more or one fewer House
    # lane and with trial Saturdays switched. Reported only; it never sets ``fragile``.
    what_if: list[SensRow] = []
    meta: contract.ReportMeta | None = None
    inputs: Portfolio | None = None
    gates: dict[str, contract.CaseGates] = {}
    # Which solver produced the recommended plan ("beam", "mip" or "cp"), and why a requested
    # exact solver was not used (one note per search that fell back to the beam).
    solver: str = "beam"
    solver_notes: list[str] = []
    # The recommended order simulated as a policy (see ``policy``), when the portfolio has trial
    # length ranges, House chances or momentum; ``policy_note`` says why it was skipped.
    policy: PolicyResult | None = None
    policy_note: str | None = None
    # With the policy simulation and more than one top plan: each top plan scored as a policy.
    # The recommended plan is the best of these that meets ``on_time_target``.
    policy_plans: list[PolicyPlan] = []


# ------------------------------------------------------------------- top level


@dataclass
class Loaded:
    pf: Portfolio
    preps: dict[str, Prepared]
    p0: dict[str, float]
    gates: dict[str, SimArticle] = field(default_factory=dict)
    # With roster changes: P0 for each epoch (index 0 = ``p0``; with House changes one per roster
    # pair, see ``pair_index``) and the preps of each roster pair other than (0, 0).
    p0_epochs: dict[str, list[float]] = field(default_factory=dict)
    epoch_preps: dict[str, dict[tuple[int, int], Prepared]] = field(default_factory=dict)
    source: str | None = None  # the portfolio file, when loaded from one

    def prep_at(self, cid: str, epoch: int, house_epoch: int = 0) -> Prepared | None:
        if (house_epoch, epoch) != (0, 0) and cid in self.epoch_preps:
            return self.epoch_preps[cid][(house_epoch, epoch)]
        return self.preps.get(cid)


def deterministic_articles(loaded: Loaded) -> dict[str, DeterministicArticle]:
    """Deterministic bounds (with the binding-gate pivot list) for each scenario candidate."""
    out: dict[str, DeterministicArticle] = {}
    for c in loaded.pf.candidates:
        prep = loaded.preps.get(c.id)
        if prep is None:
            continue
        # Same article as the gate-path row: the one the simulation reported.
        sim = loaded.gates.get(c.id)
        art = c.article or (sim.article if sim else prep.scenario.articles[0])
        out[c.id] = evaluate_article(
            prep, art, path_for(prep.rules, prep.scenario, default_path(prep))
        )
    return out


def _p_removal_of(
    prep: Prepared, c: PortfolioCandidate, draws: int, gate: bool = True
) -> tuple[float, SimArticle | None]:
    """P0 of a scenario candidate, and (if ``gate``) the gate path of its likeliest article."""
    path_ = path_for(prep.rules, prep.scenario, default_path(prep))
    seed, rho = prep.scenario.seed, prep.scenario.rho
    if c.article is not None or len(prep.scenario.articles) == 1:
        art = c.article or prep.scenario.articles[0]
        sim = simulate_article(prep, art, path_, draws, seed, rho, detail=gate)
        return sim.p_complete, sim
    # Removal happens if any article convicts: one joint simulation over articles.
    arts = list(prep.scenario.articles)
    raws = run_raw_articles(prep, arts, path_, draws, seed, rho, decisive=gate)
    p = float(any_complete(raws).mean())
    if not gate:
        return p, None
    best = max(arts, key=lambda a: float(raws[a].complete.mean()))
    return p, summarize_raw(raws[best], best, path_, draws, detail=True)


def load(path: str | Path) -> Loaded:
    pf = load_portfolio(path)
    preps: dict[str, Prepared] = {}
    p0: dict[str, float] = {}
    gates: dict[str, SimArticle] = {}
    p0_epochs: dict[str, list[float]] = {}
    later: dict[str, dict[tuple[int, int], Prepared]] = {}
    dates = change_dates(pf)
    for c in pf.candidates:
        if c.scenario is not None:
            spath = resolve(c.scenario, path)
            prep = prepare(spath)
            preps[c.id] = prep
            p, sim = _p_removal_of(prep, c, pf.draws)
            assert sim is not None
            p0[c.id], gates[c.id] = p, sim
            if pf.roster_changes:
                # One P0 per roster pair, computed once here and looked up by House vote and
                # trial start.
                later[c.id] = roster_preps(pf, spath, f"candidate {c.id}")
                # Report warnings that only appear under a later roster (for example a new seat
                # whose bloc has no prior), with the date the roster takes effect.
                for (h, e), ep in later[c.id].items():
                    for w in ep.warnings:
                        where = roster_label(dates, h, e)
                        if w not in prep.warnings and f"{where}: {w}" not in prep.warnings:
                            prep.warnings.append(f"{where}: {w}")
                seen: dict[int, float] = {id(prep): p}
                vals = {(0, 0): p}
                for key, ep in later[c.id].items():
                    if id(ep) not in seen:
                        seen[id(ep)] = _p_removal_of(ep, c, pf.draws, gate=False)[0]
                    vals[key] = seen[id(ep)]
                n = len(dates)
                if has_house_changes(pf):
                    # A pair with the House epoch after the Senate one never occurs; it repeats
                    # the value with both rosters at the Senate epoch.
                    p0_epochs[c.id] = [
                        vals[(min(h, e), e)] for h in range(n + 1) for e in range(n + 1)
                    ]
                else:
                    p0_epochs[c.id] = [vals[(0, e)] for e in range(n + 1)]
        else:
            assert c.p is not None
            p0[c.id] = c.p
    return Loaded(pf, preps, p0, gates, p0_epochs, later, source=str(path))


def make_ctx(
    pf: Portfolio,
    p0: dict[str, float],
    delta: float | None = None,
    scale: float = 1.0,
    p0e: dict[str, list[float]] | None = None,
) -> tuple[Ctx, list[Dropped]]:
    """Search context and the candidates dropped before search.

    ``p0e`` gives P0 per roster epoch for candidates whose P0 depends on the roster; a list must
    have one entry per epoch (``len(change_dates(pf)) + 1``), or with House changes one per
    (House epoch, Senate epoch) pair (that number squared, see ``pair_index``).
    """
    cands = {c.id: c for c in pf.candidates}
    dates = change_dates(pf)
    house = has_house_changes(pf)
    want = (len(dates) + 1) ** 2 if house else len(dates) + 1
    rows = {k: tuple(v) for k, v in (p0e or {}).items()}
    for k, row in rows.items():
        if len(row) != want:
            raise PortfolioError(f"candidate {k}: {len(row)} epoch P0 values for {want}")
    ctx = Ctx(
        pf,
        cands,
        p0,
        make_calendars(pf),
        pf.fatigue_delta if delta is None else delta,
        scale,
        p0e=rows,
        dates=dates,
        house_changes=house,
        floor=Floor(pf) if floor_mode(pf) else None,
    )
    dropped: list[Dropped] = []
    for c in pf.candidates:
        if c.variant_of is not None:
            continue
        lo, hi = ctx.p0_range(c.id)
        if hi < pf.p_floor:
            detail = f"P={hi:.3f} < p_floor {pf.p_floor}"
            if hi > lo:
                detail = f"P at most {hi:.3f} under any roster < p_floor {pf.p_floor}"
            dropped.append(Dropped(id=c.id, reason="LOW_P", detail=detail))
            continue
        alone = replace(ctx, eligible=[c.id])
        if place(alone, c.id, initial_state(alone), 0) is None and not c.after:
            dropped.append(
                Dropped(
                    id=c.id,
                    reason="NO_FIT",
                    detail="cannot finish by its deadline even if scheduled first",
                )
            )
            continue
        ctx.eligible.append(c.id)
    return ctx, dropped


def _left_out(ctx: Ctx, order: tuple[str, ...]) -> list[Dropped]:
    """A reason for every eligible candidate that the recommended order does not try."""
    out: list[Dropped] = []
    chosen = set(order)
    for cid in ctx.eligible:
        if cid in chosen:
            continue
        by = [o for o in order if excluded_pair(ctx, cid, o)]
        missing = [d for d in ctx.cands[cid].after if d not in chosen]
        if by:
            out.append(Dropped(id=cid, reason="EXCLUDED", detail=f"excluded by {', '.join(by)}"))
        elif missing:
            out.append(
                Dropped(
                    id=cid,
                    reason="DEPENDENCY_DROPPED",
                    detail=f"waits on {', '.join(missing)}, which is not in the plan",
                )
            )
        else:
            out.append(
                Dropped(
                    id=cid,
                    reason="NOT_SELECTED",
                    detail="fits on its own, but the best plan has more expected value without it",
                )
            )
    return out


SOLVERS = ("beam", "mip", "cp")
SOLVER_NAMES = {"mip": "MIP", "cp": "CP-SAT"}


@dataclass
class SolverChoice:
    """How to search: ``beam`` (the default search), ``mip`` (see ``portfolio_mip``) or ``cp``
    (see ``portfolio_cp``).

    ``time_limit`` is the exact solver's time limit in seconds for each search (CPU time for the
    MIP, wall time for CP-SAT); ``notes`` collects why a requested exact solver fell back to the
    beam.
    """

    name: str = "beam"
    time_limit: float | None = None
    notes: list[str] = field(default_factory=list)


def _best_value(
    ctx: Ctx, exhaustive: bool, how: SolverChoice | None = None, label: str = ""
) -> tuple[tuple[str, ...], float, list[Plan], str]:
    """Recommended order, its value, the plans found and the solver that found them.

    With ``how.name`` "mip" or "cp" the beam's answer is replaced only by a plan that exact solver
    proves best; otherwise the beam's answer stands and ``how.notes`` says why.
    """
    plans = search(ctx, exhaustive)
    if has_succession(ctx):
        o, v, _ = best_with_succession(ctx, plans)
    else:
        o, v = plans[0].order, plans[0].value
    if how is None or how.name not in SOLVER_NAMES:
        return o, v, plans, "beam"
    beam = plans[0]
    first = beam if beam.order else None
    if how.name == "cp":
        from .portfolio_cp import solve_cp  # imports this module

        out = solve_cp(ctx, how.time_limit, start=first)
    else:
        from .portfolio_mip import solve_mip  # imports this module

        out = solve_mip(ctx, how.time_limit, start=first)
    who = SOLVER_NAMES[how.name]
    where = f"{label}: " if label else ""
    if out.status == "unsupported":
        how.notes.append(f"{where}{who} not used: {out.note}; used the beam search")
    elif out.status == "unreached":
        how.notes.append(
            f"{where}{who} proved a bound E={out.bound:.3f} that no plan built one case at a "
            f"time was found to reach (the program can run House work out of trial order); "
            f"used the beam search (E={beam.value:.3f}, not proved optimal)"
        )
    elif out.status == "model_error" and out.note:
        how.notes.append(
            f"{where}{out.note}; used the beam search (E={beam.value:.3f}, not proved optimal). "
            f"Please report this as a bug"
        )
    elif out.status == "model_error":
        how.notes.append(
            f"{where}{who} program is stricter than the search (its optimum E={out.bound:.3f} "
            f"is below a plan the search built); used the beam search (E={beam.value:.3f}, not "
            f"proved optimal). Please report this as a bug"
        )
    elif out.status != "optimal" or out.plan is None:
        limit = "" if how.time_limit is None else f" at its {how.time_limit:g} s time limit"
        how.notes.append(
            f"{where}{who} stopped{limit} before proving a result; used the beam search"
        )
    elif out.plan.value < beam.value - 1e-9:  # never expected: ties and near-ties keep the beam
        how.notes.append(
            f"{where}{who} result E={out.plan.value:.3f} is below the beam's "
            f"E={beam.value:.3f}; used the beam search"
        )
    else:
        return out.plan.order, out.plan.value, [out.plan], how.name
    return o, v, plans, "beam"


def _order_value(ctx: Ctx, order: tuple[str, ...]) -> float:
    if has_succession(ctx):
        return evaluate_branching(ctx, order)[0]
    return schedule_order(ctx, order).value


def tornadoes(loaded: Loaded, ctx: Ctx, order: tuple[str, ...]) -> dict[str, Tornado]:
    """One-notch sensitivity of each scenario candidate's P in the recommended order.

    A candidate in the order is measured at its position there (its attempt number in the
    order's schedule, without succession branches), so fatigue applies. A candidate left out is
    measured alone, without a fatigue bar.
    """
    slots = {s.id: s for s in schedule_order(ctx, order).slots}
    attempts = {cid: s.attempt for cid, s in slots.items()}
    out: dict[str, Tornado] = {}
    for c in loaded.pf.candidates:
        # A case in the order is measured under the roster in force when its trial starts.
        epoch = slots[c.id].epoch if c.id in slots else 0
        house_epoch = slots[c.id].house_epoch if c.id in slots else 0
        prep = loaded.prep_at(c.id, epoch, house_epoch)
        if prep is None:
            continue
        art = c.article
        if art is None and len(prep.scenario.articles) == 1:
            art = prep.scenario.articles[0]
        fat = (loaded.pf.fatigue_delta, attempts[c.id]) if c.id in attempts else None
        t = tornado(
            prep,
            art,
            loaded.pf.draws,
            cid=c.id,
            label=prep.scenario.target.name,
            fatigue=fat,
            base=ctx.p0_of(c.id, house_epoch, epoch),
        )
        if epoch or house_epoch:
            when = (
                "in force at the House vote and the trial's start"
                if house_epoch
                else ("in force at the trial's start")
            )
            t.notes.append(f"{roster_label(ctx.dates, house_epoch, epoch)} ({when})")
        if fat is None:
            t.notes.append("not in the recommended order; measured alone")
        out[c.id] = t
    return out


def solve(
    loaded: Loaded,
    exhaustive: bool = False,
    joint: bool = True,
    sensitivities: bool = True,
    solver: str = "beam",
    time_limit: float | None = 60.0,
) -> PortfolioResult:
    """Best plans, the recommended order and its sensitivity.

    With succession rules, the recommended order is the one that is best once removals are
    allowed to change later cases; dropped reasons and sensitivity are reported for that order.
    ``sensitivities`` adds the one-notch tornado data for each scenario candidate.

    ``solver="mip"`` or ``"cp"`` runs the beam search and then the exact program of
    ``portfolio_mip`` or ``portfolio_cp`` (warm-started with the beam's best plan, ``time_limit``
    seconds per search: CPU time for the MIP, wall time for CP-SAT) for the plan,
    each sensitivity row and each what-if setting. It reports the single plan proved best, and
    keeps the beam's answer, with a note in ``solver_notes``, wherever the program times out,
    cannot model the portfolio or cannot prove a plan optimal.
    """
    if solver not in SOLVERS:
        raise PortfolioError(f"unknown solver {solver!r}; expected one of {', '.join(SOLVERS)}")
    if solver in SOLVER_NAMES and exhaustive:
        raise PortfolioError(f"--exhaustive and --solver {solver} cannot be combined")
    if time_limit is not None and time_limit <= 0:
        raise PortfolioError("time limit must be positive")
    if solver == "cp":
        from .portfolio_cp import _cp

        _cp()  # fail before the search when OR-Tools is not installed
    how = SolverChoice(solver, time_limit)
    pf, p0, p0e = loaded.pf, loaded.p0, loaded.p0_epochs
    ctx, dropped = make_ctx(pf, p0, p0e=p0e)
    if solver in SOLVER_NAMES:
        from .portfolio_mip import unsupported

        why = unsupported(ctx)
        if why is not None:  # say it once rather than for every sensitivity row
            who = SOLVER_NAMES[solver]
            why = why.replace("the MIP", who)
            how = SolverChoice("beam", time_limit, [f"{who} not used: {why}; used the beam search"])
    order, _, plans, used = _best_value(ctx, exhaustive, how)
    fixed = order  # the best on the fixed calendar, before any choice by simulation
    tops: list[PlanOut] = []
    seen: set[tuple[str, ...]] = set()
    for p in plans:
        if p.order in seen or not p.order:
            continue
        seen.add(p.order)
        tops.append(
            PlanOut(
                order=list(p.order),
                expected_removals=p.value,
                slots=[s.model_copy() for s in p.slots],
            )
        )
        if len(tops) >= pf.top:
            break
    policy: PolicyResult | None = None
    policy_note: str | None = None
    policy_plans: list[PolicyPlan] = []
    orders = [tuple(t.order) for t in tops]
    if order and order not in orders:  # the succession order, or none reported
        orders.insert(0, order)
    if joint and order and needs_policy(pf, {c for o in orders for c in o}):
        policy_note = policy_unsupported(ctx)
        if policy_note is None:
            # The search keeps only the best ordering of each set of cases, so also try each
            # swap of two neighbours in the recommended order (momentum and uncertain lengths
            # can favour another ordering). A swap is kept as the cases it actually schedules.
            for i in range(len(order) - 1):
                sw = list(order)
                sw[i], sw[i + 1] = sw[i + 1], sw[i]
                got = schedule_order(ctx, tuple(sw)).order
                if got and got not in orders:
                    orders.append(got)
            values = [_order_value(ctx, o) for o in orders]
            pick, rows, results, why = choose_by_policy(loaded, ctx, orders, values)
            policy = results[pick]
            if len(orders) > 1:
                policy_plans = rows
                if orders[pick] != order:
                    among = (
                        " among the plans that meet on_time_target"
                        if any(r.policy_value > rows[pick].policy_value + 1e-9 for r in rows)
                        else ""
                    )
                    policy.notes.insert(
                        0,
                        f"recommended by simulation: of {len(orders)} plans scored as policies "
                        f"(the top plans and each neighbour swap of the best), "
                        f"{' > '.join(orders[pick])} has the best expected removals{among}",
                    )
                    order = orders[pick]
                    if all(tuple(t.order) != order for t in tops):
                        plan = schedule_order(ctx, order)
                        tops.insert(
                            0,
                            PlanOut(
                                order=list(order),
                                expected_removals=plan.value,
                                slots=[x.model_copy() for x in plan.slots],
                            ),
                        )
                    tops.sort(key=lambda t: tuple(t.order) != order)  # chosen plan first
            if why:
                policy.notes.insert(0, why)
    dropped += _left_out(ctx, order)
    # When the simulation picked another order, the rows below measure regret beyond the gap
    # to the fixed-calendar best already accepted at the supplied settings.
    gap = max(0.0, _order_value(ctx, fixed) - _order_value(ctx, order)) if order != fixed else 0.0
    sens = sensitivity(pf, p0, order, exhaustive, p0e, how, gap)
    res = PortfolioResult(
        plans=tops,
        dropped=dropped,
        sensitivity=sens,
        fragile=any(r.fragile for r in sens),
        exhaustive=exhaustive,
        p0=p0,
        epochs=list(ctx.dates),
        p0_epochs=p0e,
        gate_paths=loaded.gates,
        pivots=deterministic_articles(loaded),
        labels={cid: prep.scenario.target.name for cid, prep in loaded.preps.items()},
        solver=used,
    )
    if has_succession(ctx):
        v, tree = evaluate_branching(ctx, order)
        res.succession_order, res.succession_value, res.decision_tree = list(order), v, tree
    if joint and order:
        res.removals_dist = removals_dist(loaded, ctx, order)
    res.policy, res.policy_note, res.policy_plans = policy, policy_note, policy_plans
    if sensitivities:
        res.tornado = tornadoes(loaded, ctx, order)
        res.what_if = what_if_rows(pf, p0, order, exhaustive, p0e, how, gap)
    res.solver_notes = how.notes
    contract.extend(res, loaded, ctx, order, exhaustive)
    return res


def sensitivity(
    pf: Portfolio,
    p0: dict[str, float],
    base: tuple[str, ...],
    exhaustive: bool,
    p0e: dict[str, list[float]] | None = None,
    how: SolverChoice | None = None,
    gap: float = 0.0,
) -> list[SensRow]:
    """Regret of keeping ``base`` when fatigue or durations differ from the inputs.

    ``how`` picks the solver for each row's best value (see ``_best_value``). ``gap`` is the
    shortfall of ``base`` already accepted at the supplied settings (when the policy simulation
    chose it over the fixed-calendar best); only regret beyond it counts.
    """
    rows: list[SensRow] = []
    cases: list[tuple[str, float, float]] = [
        (f"fatigue delta {d:+.1f}", d, 1.0) for d in SENS_DELTAS
    ]
    cases += [(f"durations x{s}", pf.fatigue_delta, s) for s in SENS_SCALES]
    for label, d, s in cases:
        ctx, _ = make_ctx(pf, p0, d, s, p0e)
        _, best, _, _ = _best_value(ctx, exhaustive, how, label)
        base_v = _order_value(ctx, base)
        regret = max(0.0, best - base_v - gap)
        slots = [s.model_copy() for s in schedule_order(ctx, base).slots]
        contract.annotate(ctx, slots)
        rows.append(
            SensRow(
                label=label,
                best=best,
                base_rescheduled=base_v,
                regret=regret,
                fragile=regret > max(0.01, 0.05 * best),
                slots=slots,
            )
        )
    return rows


def _floor_share_variant(pf: Portfolio) -> tuple[str, Portfolio] | None:
    """Half-day trials (two side by side) when trials take full days, and the reverse.

    None when the Senate floor is already reduced below a full day, where neither is a simple
    switch, or when the variant does not validate.
    """
    f = pf.senate
    if f.floor_capacity < 1.0 - EPS:
        return None
    if f.trial_share >= 1.0 - EPS:
        label = "half-day trials, two at a time"
        upd = {"trial_share": 0.5, "max_concurrent_trials": max(2, f.max_concurrent_trials)}
    else:
        label = "full-day trials, one at a time"
        upd = {"trial_share": 1.0, "max_concurrent_trials": 1}
    try:
        senate = SenateFloor.model_validate(f.model_dump() | upd)
        alt = Portfolio.model_validate(pf.model_dump() | {"senate": senate.model_dump()})
    except ValueError:
        return None
    return label, alt


def what_if_rows(
    pf: Portfolio,
    p0: dict[str, float],
    base: tuple[str, ...],
    exhaustive: bool,
    p0e: dict[str, list[float]] | None = None,
    how: SolverChoice | None = None,
    gap: float = 0.0,
) -> list[SensRow]:
    """The recommended order under other lane and Saturday settings, and each neighbour swap.

    ``how`` picks the solver for each setting's best value (see ``_best_value``); ``gap`` is as
    in ``sensitivity``.
    """
    k = pf.house_concurrency
    sat = pf.calendar.trial_saturdays
    variants: list[tuple[str, Portfolio, int | None]] = []
    floor_alt = _floor_share_variant(pf)
    for lanes in (k - 1, k + 1):
        if lanes >= 1:
            alt = pf.model_copy(update={"house_concurrency": lanes})
            variants.append((f"House lanes {lanes}", alt, lanes))
    cal = pf.calendar.model_copy(update={"trial_saturdays": not sat})
    variants.append(
        (f"trial Saturdays {'off' if sat else 'on'}", pf.model_copy(update={"calendar": cal}), None)
    )
    if floor_alt is not None:
        variants.append((floor_alt[0], floor_alt[1], None))
    rows: list[SensRow] = []
    for label, alt, n_lanes in variants:
        ctx, _ = make_ctx(alt, p0, p0e=p0e)
        # The exact solvers do not model a shared floor: a row that needs one uses the beam
        # rather than adding a fallback note.
        row_how = None if alt.senate != pf.senate and senate_settings_used(alt) else how
        _, best, _, _ = _best_value(ctx, exhaustive, row_how, label)
        base_v = _order_value(ctx, base)
        regret = max(0.0, best - base_v - gap)
        slots = [s.model_copy() for s in schedule_order(ctx, base).slots]
        contract.annotate(ctx, slots)
        rows.append(
            SensRow(
                label=label,
                best=best,
                base_rescheduled=base_v,
                regret=regret,
                fragile=regret > max(0.01, 0.05 * best),
                slots=slots,
                kind="setting",
                house_lanes=n_lanes,
                senate=alt.senate if alt.senate != pf.senate else None,
            )
        )
    # Each swap of two neighbours in the recommended order, under the supplied settings.
    ctx, _ = make_ctx(pf, p0, p0e=p0e)
    base_v = _order_value(ctx, base)
    for i in range(len(base) - 1):
        swapped = (*base[:i], base[i + 1], base[i], *base[i + 2 :])
        plan = schedule_order(ctx, swapped)
        value = _order_value(ctx, swapped)
        slots = [s.model_copy() for s in plan.slots]
        contract.annotate(ctx, slots)
        regret = max(0.0, base_v - value)
        rows.append(
            SensRow(
                label=f"order: {base[i + 1]} before {base[i]}",
                best=base_v,
                base_rescheduled=value,
                regret=regret,
                fragile=False,
                slots=slots,
                kind="order",
                order=list(plan.order),
            )
        )
    return rows


# --------------------------------------------------------------- joint removals


def poisson_binomial(ps: list[float]) -> list[float]:
    dist = [1.0]
    for p in ps:
        new = [0.0] * (len(dist) + 1)
        for k, v in enumerate(dist):
            new[k] += v * (1 - p)
            new[k + 1] += v * p
        dist = new
    return dist


def _p_removal(prep: Prepared, article: str | None, draws: int, extra: float = 0.0) -> float:
    """P(removal): the given article completes, or (``article`` None) any article does."""
    if article is not None:
        return p_complete(prep, article, draws=draws, extra=extra)
    return p_any_complete(prep, draws=draws, extra=extra)


def _match_shift(prep: Prepared, article: str | None, target: float, draws: int) -> float:
    """Uniform logit shift that makes P(removal) equal ``target`` (common random numbers).

    ``article`` None means removal on any article, matching ``load``.
    """
    base = _p_removal(prep, article, draws)
    if abs(base - target) < 1e-9:
        return 0.0
    lo, hi = (-8.0, 0.0) if target < base else (0.0, 8.0)
    for _ in range(30):
        mid = (lo + hi) / 2
        if _p_removal(prep, article, draws, mid) < target:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-3:
            break
    return (lo + hi) / 2


def _tree_nodes(node: TreeNode) -> list[TreeNode]:
    out = [node]
    for child in (node.removed, node.not_removed):
        if child is not None:
            out += _tree_nodes(child)
    return out


def removals_dist(loaded: Loaded, ctx: Ctx, order: tuple[str, ...]) -> RemovalsDist:
    """Distribution of the number of removals for a fixed order.

    Each draw follows the same decision tree as ``evaluate_branching``: at a trigger the draw's own
    outcome for that trial picks the branch, so succession is resolved per draw and with the same
    timing and matching rules as the expected-value calculation.
    """
    pf = loaded.pf
    _, tree = evaluate_branching(ctx, order)
    nodes = _tree_nodes(tree)
    keys: list[tuple[str, float, int, int]] = []
    for nd in nodes:
        for key in _tried(nd):
            if key not in keys:
                keys.append(key)
    if not keys:
        return RemovalsDist(
            probabilities=[1.0],
            mean=0.0,
            sd=0.0,
            independent_sd=0.0,
            spread_ratio=1.0,
            draws=0,
            method="empty",
            notes=[],
        )
    branches = len(nodes) > 1
    fixed = sorted({k[0] for k in keys if k[0] not in loaded.preps})
    if not branches and not any(k[0] in loaded.preps for k in keys):
        dist = poisson_binomial(tree.tried_p)
        mean = sum(k * v for k, v in enumerate(dist))
        sd = math.sqrt(sum((k - mean) ** 2 * v for k, v in enumerate(dist)))
        return RemovalsDist(
            probabilities=dist,
            mean=mean,
            sd=sd,
            independent_sd=sd,
            spread_ratio=1.0,
            draws=0,
            method="poisson_binomial",
            notes=["all candidates have fixed p; exact Poisson-binomial"],
        )
    draws = pf.draws
    rng = np.random.Generator(np.random.PCG64(pf.seed))
    shared: dict[tuple[str, str], np.ndarray] = {}
    for cid, _, e, h in keys:
        prep = loaded.prep_at(cid, e, h)
        if prep is None:
            continue
        for ch, body in prep.comp.bodies.items():
            for m in body.roster:
                shared.setdefault((ch, m.bloc), rng.standard_normal(draws))
    outcome: dict[tuple[str, float, int, int], np.ndarray] = {}
    for i, (cid, p, e, h) in enumerate(keys):
        prep = loaded.prep_at(cid, e, h)
        if prep is None:
            outcome[(cid, p, e, h)] = rng.random(draws) < p
            continue
        art = ctx.cands[cid].article
        arts = [art] if art is not None else list(prep.scenario.articles)
        shift = _match_shift(prep, art, p, draws)
        path = path_for(prep.rules, prep.scenario, default_path(prep))
        raws = run_raw_articles(
            prep, arts, path, draws, pf.seed + 1000 + i, prep.scenario.rho, shift, shared
        )
        outcome[(cid, p, e, h)] = any_complete(raws)
    counts = np.zeros(draws, dtype=int)

    def walk(nd: TreeNode, mask: np.ndarray) -> None:
        for key in _tried(nd):
            counts[mask] += outcome[key][mask]
        if nd.removed is not None and nd.not_removed is not None:
            j = nd.tried.index(nd.at)
            hit = outcome[_tried(nd)[j]]
            walk(nd.removed, mask & hit)
            walk(nd.not_removed, mask & ~hit)

    walk(tree, np.ones(draws, dtype=bool))
    notes: list[str] = []
    if fixed:
        notes.append(f"fixed-p candidates drawn independently: {', '.join(fixed)}")
    notes.append("one shared party-swing stream across scenario candidates, plus member noise")
    if branches:
        notes.append("succession resolved per draw along the decision tree")
    freq = np.bincount(counts, minlength=int(counts.max()) + 1) / draws
    mean = float(counts.mean())
    sd = float(counts.std())
    if branches:
        # Which cases are tried depends on earlier outcomes, so there is no simple independent
        # benchmark; report the joint spread against itself.
        ind_sd = sd
        notes.append("no independent benchmark with succession branches; spread_ratio is 1")
    else:
        qs = [float(outcome[key].mean()) for key in _tried(tree)]
        ind_sd = math.sqrt(sum(q * (1 - q) for q in qs))
    return RemovalsDist(
        probabilities=[float(x) for x in freq],
        mean=mean,
        sd=sd,
        independent_sd=ind_sd,
        spread_ratio=sd / ind_sd if ind_sd > 0 else 1.0,
        draws=draws,
        method="joint_monte_carlo",
        notes=notes,
    )


def run_portfolio(path: str | Path, exhaustive: bool = False) -> PortfolioResult:
    return solve(load(path), exhaustive)
