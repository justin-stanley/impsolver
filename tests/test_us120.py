"""The shipped 120th-Congress roster agrees with its results file and the official counts."""

import csv
from collections import Counter
from pathlib import Path

from impsolver.loader import load_composition

REPO = Path(__file__).resolve().parents[1]


def test_us120_matches_its_results_file() -> None:
    comp = load_composition(REPO / "compositions" / "us-120.yaml")
    with (REPO / "data" / "results-120.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for chamber in ("house", "senate"):
        want = {(r["state"], r["name"], r["party"]) for r in rows if r["chamber"] == chamber}
        roster = comp.bodies[chamber].roster  # type: ignore[index]
        assert {(m.state, m.name, m.party) for m in roster} == want


def test_us120_counts_and_seats() -> None:
    comp = load_composition(REPO / "compositions" / "us-120.yaml")
    house, senate = comp.bodies["house"], comp.bodies["senate"]
    # The Clerk's list of December 17, 2026: 260 Democrats, 175 Republicans, no vacancies.
    assert Counter(m.party for m in house.roster) == {"D": 260, "R": 175}
    assert len({(m.state, m.district) for m in house.roster}) == 435
    assert Counter(m.party for m in senate.roster) == {"D": 54, "R": 44, "I": 2}
    assert set(Counter(m.state for m in senate.roster).values()) == {2}
    assert Counter(m.bloc for m in senate.roster) == {"D": 56, "R": 44}


def test_shipped_rosters_have_no_trailing_spaces() -> None:
    for name in ("us-119", "us-120"):
        text = (REPO / "compositions" / f"{name}.yaml").read_text(encoding="utf-8")
        assert not [ln for ln in text.split("\n") if ln != ln.rstrip()], name
