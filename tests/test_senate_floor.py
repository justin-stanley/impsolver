# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""The Senate floor settings: validation, and the note while the scheduler ignores them."""

import datetime as dt
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from impsolver.cli import main
from impsolver.model import Portfolio, SenateFloor
from impsolver.portfolio import pending_senate_settings, pending_senate_warning


def pf(senate: dict[str, Any] | None = None, **cand: Any) -> Portfolio:
    data: dict[str, Any] = {
        "schema_version": 1,
        "start": "2027-01-04",
        "deadline": "2028-12-15",
        "candidates": [{"id": "a", "p": 0.5, "house_days": 5, "senate_days": 10, **cand}],
    }
    if senate is not None:
        data["senate"] = senate
    return Portfolio.model_validate(data)


def test_defaults_are_one_full_day_trial_at_a_time() -> None:
    s = SenateFloor()
    assert (s.floor_capacity, s.trial_share, s.max_concurrent_trials) == (1.0, 1.0, 1)
    assert s.committee_capacity is None and s.congress_end is None and s.reserved == []
    p = pf()
    assert p.senate.is_default() and pending_senate_settings(p) == []
    assert pending_senate_warning(p) is None


def test_shares_written_as_sums_and_full_blocks_are_accepted() -> None:
    p = pf({"floor_capacity": 0.3, "trial_share": 0.1 + 0.2})
    assert p.senate.trial_share > p.senate.floor_capacity  # by floating point only
    two = pf({"trial_share": 0.5, "max_concurrent_trials": 2})
    assert two.senate.max_concurrent_trials == 2
    window = {"start": "2027-02-01", "end": "2027-02-05", "share": 1.0}
    blocked = pf({"trial_share": 0.6, "reserved": [window, {**window, "share": 0.5}]})
    assert len(blocked.senate.reserved) == 2  # trials pause through blocked floor time
    late = {"start": "2029-06-01", "end": "2029-06-05", "share": 0.5}
    carry = pf().model_dump(mode="json") | {"trial_carryover": True, "senate": {"reserved": [late]}}
    assert Portfolio.model_validate(carry).senate.reserved[0].start == dt.date(2029, 6, 1)


def test_full_settings_parse() -> None:
    p = pf(
        {
            "trial_share": 0.5,
            "committee_capacity": 2,
            "congress_end": "2029-01-03",
            "reserved": [
                {"start": "2027-09-08", "end": "2027-09-30", "share": 0.5, "label": "approps"}
            ],
        },
        senate_days_range={"low": 8, "mode": 10, "high": 30},
        transmittal_days=3,
        pretrial_days=2,
    )
    assert p.senate.reserved[0].label == "approps"
    assert p.candidates[0].senate_days_range is not None
    assert pending_senate_settings(p) == [
        "senate",
        "candidate a: senate_days_range",
        "candidate a: transmittal_days",
        "candidate a: pretrial_days",
    ]


@pytest.mark.parametrize(
    ("senate", "cand", "msg"),
    [
        ({"trial_share": 0.8, "floor_capacity": 0.5}, {}, "larger than"),
        ({"max_concurrent_trials": 3}, {}, "do not fit in floor_capacity"),
        ({"max_concurrent_trials": 3, "trial_share": 0.5}, {}, "do not fit in floor_capacity"),
        (
            {"reserved": [{"start": "2020-01-01", "end": "2020-02-01", "share": 0.5}]},
            {},
            "outside the planning window",
        ),
        (
            {
                "congress_end": "2028-01-03",
                "reserved": [{"start": "2028-03-01", "end": "2028-03-05", "share": 0.5}],
            },
            {},
            "outside the planning window",
        ),
        (
            {},
            {
                "senate_committee": True,
                "senate_days_range": {"low": 5, "mode": 10, "high": 20},
            },
            "senate_days_range is for floor trials",
        ),
        (
            {"reserved": [{"start": "2027-02-05", "end": "2027-02-01", "share": 0.1}]},
            {},
            "end is before start",
        ),
        ({"congress_end": "2026-12-31"}, {}, "congress_end is before start"),
        ({"committee_capacity": 0}, {}, "greater than or equal to 1"),
        ({}, {"senate_days_range": {"low": 5, "mode": 4, "high": 9}}, "low <= mode <= high"),
        ({}, {"senate_days_range": {"low": 11, "mode": 12, "high": 20}}, "within"),
        ({}, {"pretrial_days": -1}, "greater than or equal to 0"),
    ],
)
def test_bad_settings_are_rejected(senate: dict[str, Any], cand: dict[str, Any], msg: str) -> None:
    with pytest.raises(ValidationError, match=msg):
        pf(senate, **cand)


def test_cli_warns_that_settings_are_not_scheduled_yet(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    f = tmp_path / "pf.yaml"
    f.write_text(
        "schema_version: 1\nstart: 2027-01-04\ndeadline: 2028-12-15\ndraws: 200\n"
        "senate: {trial_share: 0.5}\n"
        "candidates:\n  - {id: a, p: 0.5, house_days: 5, senate_days: 5, pretrial_days: 2}\n"
    )
    for args in (["validate", "--portfolio", str(f)], ["portfolio", str(f)]):
        assert main(args) == 0
        err = capsys.readouterr().err
        assert "not scheduled yet" in err and "senate, candidate a: pretrial_days" in err
