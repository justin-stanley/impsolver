# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""Validation of the Senate floor settings."""

from typing import Any

import pytest
from pydantic import ValidationError

from impsolver.model import Portfolio, SenateFloor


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
    assert p.senate.is_default()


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


@pytest.mark.parametrize(
    ("senate", "cand", "msg"),
    [
        ({"trial_share": 0.8, "floor_capacity": 0.5}, {}, "larger than"),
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
