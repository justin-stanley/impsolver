# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""Scheduling on a shared Senate floor, with pretrial, transmittal and the end of the Congress."""

import dataclasses
import datetime as dt
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from impsolver.contract import annotate, drop_numbers
from impsolver.model import Portfolio
from impsolver.portfolio import (
    Dropped,
    Floor,
    floor_mode,
    initial_state,
    make_ctx,
    place,
    schedule_order,
    search,
)
from impsolver.portfolio_mip import solve_mip

D = dt.date


def pf(cands: list[dict[str, Any]], **kw: Any) -> Portfolio:
    data: dict[str, Any] = {
        "schema_version": 1,
        "start": "2027-01-04",  # a Monday
        "deadline": "2027-12-17",
        "draws": 200,
        "calendar": {"trial_saturdays": False},
        "candidates": cands,
    }
    data.update(kw)
    return Portfolio.model_validate(data)


def c(cid: str, p: float = 0.5, h: int = 5, s: int = 10, **kw: Any) -> dict[str, Any]:
    return {"id": cid, "p": p, "house_days": h, "senate_days": s, **kw}


def ctx_of(p: Portfolio):  # type: ignore[no-untyped-def]
    return make_ctx(p, {x.id: x.p or 0.0 for x in p.candidates})[0]


def slots(p: Portfolio, order: tuple[str, ...]):  # type: ignore[no-untyped-def]
    return {s.id: s for s in schedule_order(ctx_of(p), order).slots}


def test_defaults_keep_the_simple_model() -> None:
    p = pf([c("a")])
    assert not floor_mode(p) and ctx_of(p).floor is None


@st.composite
def portfolios(draw: st.DrawFn) -> Portfolio:
    n = draw(st.integers(1, 5))
    cands = []
    for i in range(n):
        kw: dict[str, Any] = {}
        if draw(st.integers(0, 2)) == 0:
            kw["senate_committee"] = True
            kw["committee_floor_days"] = draw(st.integers(0, 3))
        if draw(st.integers(0, 2)) == 0:
            kw["deadline"] = (
                D(2027, 3, 1) + dt.timedelta(days=draw(st.integers(0, 150)))
            ).isoformat()
        if i and draw(st.integers(0, 3)) == 0:
            kw["after"] = [f"c{draw(st.integers(0, i - 1))}"]
        cands.append(
            c(
                f"c{i}",
                draw(st.floats(0.06, 0.99)),
                h=draw(st.integers(5, 40)),
                s=draw(st.integers(3, 30)),
                **kw,
            )
        )
    return pf(
        cands,
        deadline="2027-08-31",
        house_concurrency=draw(st.integers(1, 2)),
        fatigue_delta=draw(st.sampled_from([0.0, 0.3, -0.2])),
    )


@settings(max_examples=40, deadline=None)
@given(portfolios())
def test_shared_floor_code_with_default_settings_matches_the_simple_model(p: Portfolio) -> None:
    simple = ctx_of(p)
    shared = dataclasses.replace(simple, floor=Floor(p))
    a, b = search(simple)[0], search(shared)[0]
    assert abs(a.value - b.value) < 1e-9
    b = schedule_order(shared, a.order)  # ties may pick another order; compare the same one
    assert abs(a.value - b.value) < 1e-9
    # The simple model may report a trial starting on the day after the House vote even when
    # the Senate does not sit that day; the shared floor reports the first sitting day.
    first = simple.cals.trial.nth_from
    for x, y in zip(a.slots, b.slots, strict=True):
        assert (x.house_start, x.house_end) == (y.house_start, y.house_end)
        assert x.trial_end == y.trial_end
        if x.trial_end >= x.trial_start:
            assert first(x.trial_start, 1) == first(y.trial_start, 1)


@st.composite
def shared_portfolios(draw: st.DrawFn) -> Portfolio:
    base = draw(portfolios())
    share = draw(st.sampled_from([0.5, 1.0]))
    senate: dict[str, Any] = {
        "trial_share": share,
        "max_concurrent_trials": draw(st.integers(1, 2)) if share == 0.5 else 1,
    }
    if draw(st.booleans()):
        senate["committee_capacity"] = 1
    if draw(st.booleans()):
        senate["reserved"] = [
            {"start": "2027-03-01", "end": "2027-03-26", "share": draw(st.sampled_from([0.5, 1.0]))}
        ]
    return base.model_copy(
        update={
            "senate": Portfolio.model_validate(
                {**base.model_dump(mode="json"), "senate": senate}
            ).senate
        }
    )


@settings(max_examples=40, deadline=None)
@given(shared_portfolios())
def test_pruned_equals_exhaustive_on_a_shared_floor(p: Portfolio) -> None:
    ctx = ctx_of(p)
    a = search(ctx)[0]
    b = search(ctx, exhaustive=True)[0]
    assert abs(a.value - b.value) < 1e-9
    assert abs(schedule_order(ctx, a.order).value - a.value) < 1e-9


def test_half_day_trials_run_side_by_side_and_take_twice_as_long() -> None:
    p = pf(
        [c("a", s=10), c("b", s=10)],
        house_concurrency=2,
        senate={"trial_share": 0.5, "max_concurrent_trials": 2},
    )
    got = slots(p, ("a", "b"))
    assert got["a"].trial_start == got["b"].trial_start == D(2027, 1, 11)
    assert got["a"].trial_end == got["b"].trial_end == D(2027, 2, 5)  # 20 sitting days
    one = slots(pf([c("a", s=10), c("b", s=10)], house_concurrency=2), ("a", "b"))
    assert one["b"].trial_start == one["a"].trial_end + dt.timedelta(days=1)


def test_trials_pause_through_reserved_floor_time() -> None:
    p = pf(
        [c("a", s=10)],
        senate={"reserved": [{"start": "2027-01-18", "end": "2027-01-29", "share": 1.0}]},
    )
    got = slots(p, ("a",))["a"]
    # Sits Jan 11-15, pauses two weeks, sits Feb 1-5.
    assert (got.trial_start, got.trial_end) == (D(2027, 1, 11), D(2027, 2, 5))
    partial = pf(
        [c("a", s=10)],
        senate={
            "trial_share": 0.5,
            "reserved": [{"start": "2027-01-18", "end": "2027-01-29", "share": 0.5}],
        },
    )
    got = slots(partial, ("a",))["a"]
    # A half-day trial keeps sitting beside half-day business: 20 sitting days, no pause.
    assert (got.trial_start, got.trial_end) == (D(2027, 1, 11), D(2027, 2, 5))


def test_committee_capacity_serializes_committees() -> None:
    cands = [
        c("a", s=10, senate_committee=True, committee_floor_days=1),
        c("b", s=10, senate_committee=True, committee_floor_days=1),
    ]
    free = slots(pf(cands, house_concurrency=2), ("a", "b"))
    assert free["a"].committee_start == free["b"].committee_start
    capped = slots(pf(cands, house_concurrency=2, senate={"committee_capacity": 1}), ("a", "b"))
    assert capped["b"].committee_start == capped["a"].committee_end + dt.timedelta(days=3)
    assert capped["b"].trial_start > capped["a"].trial_end


def test_transmittal_and_pretrial_delay_the_trial() -> None:
    base = slots(pf([c("a")]), ("a",))["a"]
    # The simple model starts the trial the day after the vote, a Saturday it does not sit.
    assert base.house_end == D(2027, 1, 8) and base.trial_start == D(2027, 1, 9)
    held = slots(pf([c("a", transmittal_days=7, pretrial_days=3)]), ("a",))["a"]
    # Articles sent Jan 16 (Saturday); pretrial Jan 18-20; trial from Jan 21.
    assert held.ready == D(2027, 1, 21) and held.trial_start == D(2027, 1, 21)


def test_congress_end_stops_a_late_trial() -> None:
    p = pf([c("a", s=10)], deadline="2029-06-01", start="2028-12-04", trial_carryover=True)
    assert place(ctx_of(p), "a", initial_state(ctx_of(p)), 0) is not None
    ended = p.model_copy(
        update={"senate": p.senate.model_copy(update={"congress_end": D(2028, 12, 20)})}
    )
    assert place(ctx_of(ended), "a", initial_state(ctx_of(ended)), 0) is None


def test_mip_does_not_model_senate_settings() -> None:
    out = solve_mip(ctx_of(pf([c("a", pretrial_days=2)])))
    assert out.status == "unsupported" and "pretrial" in out.note


def test_a_reduced_floor_slows_a_trial_even_at_the_full_reduced_share() -> None:
    p = pf([c("a", s=10)], senate={"floor_capacity": 0.5, "trial_share": 0.5})
    assert floor_mode(p)
    got = slots(p, ("a",))["a"]
    assert (got.trial_start, got.trial_end, got.sat_days) == (D(2027, 1, 11), D(2027, 2, 5), 20)


def test_huge_pretrial_or_transmittal_does_not_fit_instead_of_crashing() -> None:
    for kw in ({"pretrial_days": 900_000}, {"transmittal_days": 4_000_000}):
        p = pf([c("a", **kw)])
        assert place(ctx_of(p), "a", initial_state(ctx_of(p)), 0) is None


def test_pretrial_scales_with_duration_sensitivity_and_transmittal_does_not() -> None:
    p = pf([c("a", transmittal_days=7, pretrial_days=3)])
    ctx = dataclasses.replace(ctx_of(p), scale=2.0)
    got = place(ctx, "a", initial_state(ctx), 0)
    assert got is not None
    # Ten House days end Jan 15; articles sent Jan 23, still 7 days later; six pretrial
    # days Jan 25 to Feb 1; trial from Feb 2.
    assert got[0].house_end == D(2027, 1, 15) and got[0].ready == D(2027, 2, 2)


def test_shared_floor_budget_counts_sitting_days_and_reserved_waits() -> None:
    p = pf(
        [c("a", s=10)],
        senate={
            "trial_share": 0.5,
            "reserved": [{"start": "2027-01-11", "end": "2027-01-15", "share": 1.0}],
        },
    )
    ctx = ctx_of(p)
    plan = schedule_order(ctx, ("a",))
    budget = annotate(ctx, plan.slots)
    got = plan.slots[0]
    assert got.trial_start == D(2027, 1, 18) and got.trial_start_reason == "floor_reserved"
    assert got.trial_days == got.sat_days == 20
    floor = {r.resource: r for r in budget}["senate_floor"]
    assert floor.used == 10


def test_slack_and_no_fit_use_the_end_of_the_congress() -> None:
    p = pf(
        [c("a", s=10)],
        start="2028-12-04",
        deadline="2029-06-01",
        trial_carryover=True,
        senate={"congress_end": "2028-12-31"},
    )
    ctx = ctx_of(p)
    plan = schedule_order(ctx, ("a",))
    annotate(ctx, plan.slots)
    s = plan.slots[0]
    assert s.slack_days is not None and s.slack_days < 30  # counted to Dec 31, not June
    late = p.model_copy(
        update={"senate": p.senate.model_copy(update={"congress_end": D(2028, 12, 15)})}
    )
    lctx = ctx_of(late)
    assert place(lctx, "a", initial_state(lctx), 0) is None
    d = Dropped(id="a", reason="NO_FIT", detail="")
    drop_numbers(lctx, (), [d], exhaustive=True)
    assert d.numbers["deadline"] == "2028-12-14"  # the Congress ends at noon
    assert str(d.numbers["earliest_end"]) > "2028-12-15"  # found with the Congress end lifted
