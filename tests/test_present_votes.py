# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""Members who answer "present" (``present_votes``): on neither side, but in the chamber."""

from __future__ import annotations

import json
import shutil
import subprocess
from typing import Any

import numpy as np
import pytest

from impsolver.contract import gate_detail
from impsolver.deterministic import evaluate
from impsolver.flips import find_flips
from impsolver.model import Composition, RuleSet
from impsolver.paths import build_path
from impsolver.prepare import Prepared, ScenarioError
from impsolver.simulate import run_raw, simulate
from impsolver.views_votes import bloc_table, required_with_absences, tally_summary
from impsolver.views_whatif import WHATIF_MATH
from tests.conftest import make_comp, make_prep

SURE = {"Y": {"*": 1.0}, "N": {"*": 0.0}, "X": {"*": 1.0}}


def _gate(prep: Prepared, stage: str) -> Any:
    return next(g for g in evaluate(prep).articles[0].gates if g.stage == stage)


def _ids(prefix: str, n: int) -> list[str]:
    return [f"{prefix}-{i:03d}" for i in range(1, n + 1)]


def _roll_298() -> Composition:
    # House roll call 298, September 15, 2026, on tabling H.Res. 1486: 232 yea, 147 nay,
    # 47 present, 7 not voting. https://clerk.house.gov/evs/2026/roll298
    # A nay is the PRO side of a motion to table. Not voting is modelled here as vacancies.
    return make_comp({"Y": 147, "N": 232, "X": 47}, {"Y": 60, "N": 40}, house_vac=9)


def test_roll_call_with_47_present(rules: RuleSet) -> None:
    listed = {i: ["H1"] for i in _ids("X", 47)}
    prep = make_prep(rules, _roll_298(), party_priors=SURE, present_votes=listed)
    g = _gate(prep, "H1")
    assert (g.pro_min, g.pro_max, g.answer_present) == (147, 147, 47)
    assert g.required == 190  # of 379 yeas and nays; with all 426 voting it would be 213
    assert g.verdict == "FAIL" and g.short_at_min == 43
    # Only the named stage is affected.
    assert _gate(prep, "H2").answer_present == 0


def test_two_thirds_counts_present_and_not_absent(rules: RuleSet) -> None:
    comp = make_comp({"Y": 435}, {"Y": 66, "N": 34})
    assert _gate(make_prep(rules, comp, party_priors=SURE), "S2").verdict == "FAIL"
    listed = {"N-001": ["*"]}
    g = _gate(make_prep(rules, comp, party_priors=SURE, present_votes=listed), "S2")
    # Answering present keeps the line at 67; being absent would lower it to 66.
    assert (g.required, g.verdict) == (67, "FAIL")


def test_present_counts_for_quorum(rules: RuleSet) -> None:
    comp = make_comp({"Y": 200, "X": 235}, {"Y": 100})
    listed = {i: ["*"] for i in _ids("X", 235)}
    g = _gate(make_prep(rules, comp, party_priors=SURE, present_votes=listed), "H2")
    assert g.verdict == "PASS" and g.required == 101


def test_simulation_agrees_with_counts(rules: RuleSet) -> None:
    listed = {i: ["H1"] for i in _ids("X", 47)}
    path = build_path(rules, "A")
    # 147 + 47 = 194 of 426 fails with everyone voting; 190 of 379 is the line with 47 present.
    for pro, wins in ((189, False), (190, True)):
        comp = make_comp({"Y": pro, "N": 379 - pro, "X": 47}, {"Y": 100}, house_vac=9)
        prep = make_prep(rules, comp, party_priors=SURE, present_votes=listed)
        raw = run_raw(prep, "I", path, 50, 0, 0.6)
        assert raw.passed[0].all() == wins and raw.passed[0].any() == wins
        assert (raw.pro[0] == pro).all() and (raw.present[0] == 426).all()


def test_no_listed_member_changes_nothing(rules: RuleSet) -> None:
    comp = make_comp({"D": 220, "R": 215}, {"D": 50, "R": 50})
    kw: dict[str, Any] = {"party_priors": {"D": {"*": 0.9}, "R": {"*": 0.4}}, "seed": 3}
    a = make_prep(rules, comp, **kw)
    b = make_prep(rules, comp, **kw, present_votes={"D-001": []})
    assert simulate(a, draws=4000) == simulate(b, draws=4000)


def test_random_absence_of_a_present_member(rules: RuleSet) -> None:
    comp = make_comp({"Y": 435}, {"Y": 60, "N": 30, "X": 10})
    listed = {i: ["*"] for i in _ids("X", 10)}
    prep = make_prep(
        rules, comp, party_priors=SURE, present_votes=listed, attendance="random", absence_rate=0.5
    )
    path = build_path(rules, "A")
    raw = run_raw(prep, "I", path, 4000, 1, 0.6, decisive=True)
    k = [s.id for s in raw.stages].index("S2")
    # Conviction needs two thirds of everyone in the chamber, those answering present included.
    want = (3 * raw.pro[k] >= 2 * raw.present[k]) & (raw.present[k] >= 51)
    assert np.array_equal(raw.passed[k], want)
    assert raw.decisive is not None and raw.decisive["S2"][90:].sum() == 0


@pytest.mark.parametrize("method", ["ilp", "greedy"])
def test_flips_skip_members_answering_present(rules: RuleSet, method: str) -> None:
    listed = {i: ["H1"] for i in _ids("X", 47)}
    prep = make_prep(rules, _roll_298(), party_priors=SURE, present_votes=listed)
    r = find_flips(prep, gate="H1", method=method)
    assert r.status == "OK" and r.n_flips == 43
    assert {m.bloc for m in r.members} == {"N"}
    s2 = make_prep(
        rules,
        make_comp({"Y": 435}, {"Y": 60, "N": 30, "X": 10}),
        party_priors=SURE,
        present_votes={i: ["S2"] for i in _ids("X", 10)},
    )
    assert find_flips(s2, gate="S2", method=method).n_flips == 7


def test_unknown_names(rules: RuleSet) -> None:
    comp = make_comp({"Y": 435}, {"Y": 100})
    with pytest.raises(ScenarioError, match=r"present_votes.Y-001: unknown stage key\(s\) H9"):
        make_prep(rules, comp, present_votes={"Y-001": ["H9"]})
    assert any(
        "nobody" in w for w in make_prep(rules, comp, present_votes={"nobody": ["*"]}).warnings
    )


def test_page_shows_them(rules: RuleSet) -> None:
    listed = {i: ["H1"] for i in _ids("X", 47)}
    prep = make_prep(rules, _roll_298(), party_priors=SURE, present_votes=listed)
    path = build_path(rules, "A")
    h1, h2 = (gate_detail(prep, st, "I") for st in list(path.all_stages)[:2])
    assert (h1.present, h1.answer_present, h1.required) == (426, 47, 190)
    assert h1.cls.count("N") == 47 and h2.cls.count("N") == 0
    assert "47 answering present" in tally_summary(h1)
    assert "47 more answer present" in h1.rule.sentence
    assert "Answering present" in bloc_table(h1) and "Answering present" not in bloc_table(h2)
    assert required_with_absences(h1, 1) == 189
    x = next(b for b in h1.blocs if b.bloc == "X")
    assert (x.answer_present, x.absent, x.expected_pro) == (47, 0, 0.0)


def test_browser_math_with_present() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    two_thirds = {
        "kind": "fraction_of_present",
        "p": 2,
        "q": 3,
        "direction": "pass",
        "tie_break": "none",
        "present_in_denominator": True,
    }
    tabling = {**two_thirds, "kind": "majority_of_votes_cast", "direction": "fail"}
    skip = {**two_thirds, "present_in_denominator": False}
    calls = [(two_thirds, 90, 10), (tabling, 379, 47), (skip, 90, 10)]
    script = f"console.log(JSON.stringify({json.dumps(calls)}.map(c=>need(c[0],c[1],0,c[2]))))"
    out = subprocess.run(
        [node, "-e", WHATIF_MATH + script], capture_output=True, text=True, check=True
    )
    assert json.loads(out.stdout) == [67, 190, 60]
