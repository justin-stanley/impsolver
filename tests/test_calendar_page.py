# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""The calendar page: its browser scheduling must agree with portfolio.py on the same cases."""

from __future__ import annotations

import datetime as dt
import json
import random
import re
import shutil
import subprocess
from importlib import resources
from typing import Any

import pytest

from impsolver.calendar_page import load_calendar, page_data, render
from impsolver.cli import main
from impsolver.model import CongressCalendar, Portfolio
from impsolver.portfolio import WorkCalendar, make_ctx, schedule_order, search

CORE = str(resources.files("impsolver") / "data" / "web" / "calendar-core.js")


@pytest.fixture(scope="module")
def cal() -> CongressCalendar:
    return load_calendar("us-2027")


def _node(script: str, data: object) -> Any:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    code = (
        f"const c=require({json.dumps(CORE)});"
        "const d=JSON.parse(require('fs').readFileSync(0,'utf8'));"
        f"console.log(JSON.stringify((()=>{{{script}}})()))"
    )
    out = subprocess.run(
        [node, "-e", code], input=json.dumps(data), capture_output=True, encoding="utf-8"
    )
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _random_setup(rng: random.Random) -> dict[str, Any]:
    day = dt.date(2027, 1, 4)

    def some_day(lo: int, hi: int) -> str:
        return (day + dt.timedelta(days=rng.randint(lo, hi))).isoformat() if hi else ""

    cases = [
        {
            "name": f"c{i}",
            "house_days": rng.randint(1, 45),
            "senate_days": rng.randint(1, 40),
            "committee": rng.random() < 0.3,
            "floor_days": 2,
            "ready": some_day(0, 200) if rng.random() < 0.3 else "",
            "finish_by": some_day(60, 340) if rng.random() < 0.3 else "",
        }
        for i in range(rng.randint(1, 5))
    ]
    return {
        "start": some_day(0, 40),
        "deadline": some_day(120, 500),
        "lanes": rng.randint(1, 3),
        "saturdays": rng.random() < 0.5,
        "cases": cases,
    }


def _portfolio(setup: dict[str, Any], cal: CongressCalendar) -> Portfolio:
    calendar = cal.calendar.model_copy(update={"trial_saturdays": setup["saturdays"]})
    return Portfolio.model_validate(
        {
            "schema_version": 1,
            "start": setup["start"],
            "deadline": setup["deadline"],
            "house_concurrency": setup["lanes"],
            "calendar": calendar.model_dump(mode="json"),
            "candidates": [
                {
                    "id": c["name"],
                    "p": 1.0,
                    "house_days": c["house_days"],
                    "senate_days": c["senate_days"],
                    "senate_committee": c["committee"],
                    "committee_floor_days": c["floor_days"],
                    "release": c["ready"] or None,
                    "deadline": c["finish_by"] or None,
                }
                for c in setup["cases"]
            ],
        }
    )


def test_schedules_agree(cal: CongressCalendar) -> None:
    rng = random.Random(120)
    setups = [_random_setup(rng) for _ in range(150)]
    got = _node(
        """
        const iso = (r) => r && r.map(c.isoDate);
        return d.setups.map((s) => {
          const ctx = c.prepare(s, d.cal);
          const given = c.givenOrder(ctx, s.cases), best = c.bestOrder(ctx, s.cases);
          const last = Math.max(...best.order.map((i) => best.slots[i].trial[1]));
          return {
            given: given.order.map((i) => {
              const x = given.slots[i];
              return [s.cases[i].name, iso(x.house), iso(x.committee), iso(x.trial)];
            }),
            best: [best.order.length, best.order.length ? c.isoDate(last) : null],
          };
        });
        """,
        {"setups": setups, "cal": page_data(cal)},
    )
    fitted = 0
    for setup, js in zip(setups, got, strict=True):
        pf = _portfolio(setup, cal)
        ctx, _ = make_ctx(pf, {c.id: 1.0 for c in pf.candidates})
        plan = schedule_order(ctx, tuple(c.id for c in pf.candidates))
        want = [
            [
                s.id,
                [s.house_start.isoformat(), s.house_end.isoformat()],
                [s.committee_start.isoformat(), s.committee_end.isoformat()]
                if s.committee_start and s.committee_end
                else None,
                [s.trial_start.isoformat(), s.trial_end.isoformat()],
            ]
            for s in plan.slots
        ]
        assert js["given"] == want, setup
        plans = search(ctx, exhaustive=True)
        most = max(len(p.order) for p in plans)
        ends = [
            max(s.trial_end for s in p.slots) for p in plans if p.slots and len(p.order) == most
        ]
        assert js["best"] == [most, min(ends).isoformat() if ends else None], setup
        fitted += most
    assert fitted > 100  # the random cases are not all impossible


def test_left_out_cases_say_whether_they_fit_alone(cal: CongressCalendar) -> None:
    base = {"committee": False, "floor_days": 2, "ready": "", "finish_by": ""}
    setup = {
        "start": "2027-01-04",
        "deadline": "2027-07-31",
        "lanes": 2,
        "saturdays": True,
        "cases": [
            {"name": "long", "house_days": 20, "senate_days": 70, **base},
            {"name": "also long", "house_days": 20, "senate_days": 70, **base},
            {"name": "never", "house_days": 300, "senate_days": 5, **base},
        ],
    }
    got = _node(
        "return c.givenOrder(c.prepare(d.s, d.cal), d.s.cases).left",
        {"s": setup, "cal": page_data(cal)},
    )
    assert got == {"1": {"why": "trial", "alone": True}, "2": {"why": "house", "alone": False}}


def test_the_2027_calendar(cal: CongressCalendar) -> None:
    # The House calendar marks 33 voting weeks; its 132 vote days include Sunday, January 3.
    house = WorkCalendar(cal.calendar.house, cal.start, dt.date(2027, 12, 31))
    days = [dt.date.fromordinal(d) for d in house.days]
    assert len(days) == 131
    assert len({d.isocalendar().week for d in days}) == 33
    assert len(cal.sources) == 2 and all("https://" in s for s in cal.sources)
    for chamber in (cal.calendar.house, cal.calendar.senate):
        assert chamber.recess == sorted(chamber.recess)
        for (_, b), (c, _) in zip(chamber.recess, chamber.recess[1:], strict=False):
            assert b < c


def test_page_is_self_contained(cal: CongressCalendar) -> None:
    page = render(cal)
    assert "{{" not in page
    assert "default-src 'none'" in page
    assert not re.search(r"<(?:link|img|iframe)\b|\bsrc=|@import|url\(", page)
    assert page.count("</script>") == 4


def test_cli_writes_the_page(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "calendar.html"
    assert main(["calendar-page", "--out", str(out)]) == 0
    assert "Impeachment calendar" in out.read_text(encoding="utf-8")
    assert main(["calendar-page", "no-such-calendar"]) != 0
