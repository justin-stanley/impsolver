# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""Whip sheets: reading, writing, counting and applying them to a scenario."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from impsolver.cli import main
from impsolver.deterministic import evaluate
from impsolver.loader import load_composition, load_scenario
from impsolver.model import Composition, RuleSet
from impsolver.prepare import prepare, prepare_objects
from impsolver.whip import (
    POSITIONS,
    Entry,
    WhipError,
    count,
    load_sheet,
    parse_position,
    read_sheet,
    stage_of,
    to_scenario,
    write_sheet,
)
from tests.conftest import make_comp, make_prep

COMP = """\
schema_version: 1
name: tiny
as_of: 2027-01-03
bodies:
  house:
    seats: 5
    vacancies: 1
    members:
      - {id: H1, name: "ÁLPHA, Ann", party: D, state: AA, district: 1}
      - {id: H2, name: "VAN BRAVO, Bob, Jr.", party: D, state: AA, district: 2}
      - {id: H3, name: "SMITH, Cy", party: R, state: BB, district: 1}
      - {id: H4, name: "SMITH, Dee", party: R, state: BB, district: 2}
  senate:
    seats: 3
    members:
      - {id: S1, name: "ECHO, Eve", party: D, state: AA}
      - {id: S2, name: "FOX, Flo", party: R, state: AA}
      - {id: S3, name: "GOLF, Gus", party: I, caucus: D, state: BB}
"""
SCEN = """\
# keep this comment
schema_version: 1
target: {name: Example Official, office: cabinet_secretary}
rules: us-federal
composition: comp.yaml
party_priors:
  D: {"*": 0.9}
  R: {"*": 0.1}
"""


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    (tmp_path / "comp.yaml").write_text(COMP, encoding="utf-8")
    (tmp_path / "scenario.yaml").write_text(SCEN)
    return tmp_path


@pytest.fixture
def comp(folder: Path) -> Composition:
    return load_composition(folder / "comp.yaml")


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("Yes", "yes"),
        (" LEAN-YES ", "lean yes"),
        ("Leaning No", "lean no"),
        ("und.", "undecided"),
        ("Not Voting", "absent"),
        ("", "not recorded"),
    ],
)
def test_positions(text: str, want: str) -> None:
    assert parse_position(text) == want


def test_blank_sheet_round_trips(comp: Composition) -> None:
    given = {"H1": Entry("yes", 'said "yes", twice'), "H4": Entry("lean no")}
    text = write_sheet(comp, "house", given)
    assert text.splitlines()[0] == "id,name,party,state,district,position,notes"
    back = read_sheet(text, comp, "house")
    assert back == {**{i: Entry("not recorded") for i in ("H2", "H3")}, **given}


def test_matching_without_ids(comp: Composition) -> None:
    text = (
        "Member\tState\tDist\tStatus\nBob Van Bravo\tAA\tAA-02\tY\n"
        "ALPHA\tAA\t1\tn\nSmith\tBB\t2\tno\n"
    )
    assert read_sheet(text, comp, "house") == {
        "H1": Entry("no"),
        "H2": Entry("yes"),
        "H4": Entry("no"),
    }
    assert read_sheet("name,state,vote\nEve Echo,aa,LY\n", comp, "senate") == {
        "S1": Entry("lean yes")
    }


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("id,name\nH1,x\n", "needs a 'position' column"),
        ("name,position\nx,yes\n", "'name' and 'state' columns"),
        ("id,status,vote\nH1,y,n\n", "more than one column for position"),
        ("id,position\nH1,maybe\n", "line 2: unknown position 'maybe'"),
        ("id,position\nH9,yes\n", "line 2: no single house member of tiny matches 'H9'"),
        ("id,position\nH1,yes\n\nH1,no\n", "line 4: ÁLPHA, Ann .H1. is on the sheet twice"),
        # The surname alone is ambiguous in this state, and a seat must match its holder's name.
        ("name,state,position\nSmith,BB,yes\n", "no single house member"),
        ("name,state,district,position\nJones,BB,1,yes\n", "no single house member"),
    ],
)
def test_problems_are_reported(comp: Composition, text: str, message: str) -> None:
    with pytest.raises(WhipError, match=message):
        read_sheet(text, comp, "house")


def test_count_conviction(rules: RuleSet) -> None:
    comp = make_comp({"D": 435}, {"D": 56, "R": 44})
    ds, rs = ([m.id for m in comp.bodies["senate"].roster if m.party == p] for p in "DR")
    e = {i: Entry("yes") for i in ds}
    e |= {i: Entry("lean yes") for i in rs[:4]} | {rs[4]: Entry("undecided")}
    e |= {i: Entry("no") for i in rs[5:40]} | {rs[40]: Entry("absent"), rs[41]: Entry("present")}
    c = count(e, comp, stage_of(rules, "S2"))
    # 99 in the chamber: two thirds is 66. The member answering present stays in that base.
    assert (c.voting, c.required, c.short, c.short_with_leans) == (98, 66, 10, 6)
    assert c.pro_votes == "yea" and not c.reachable
    assert c.counts["not recorded"] == 2 and sum(c.counts.values()) == 100
    assert [m.position for m in c.unsettled] == ["lean yes"] * 4 + ["undecided"] + [
        "not recorded"
    ] * 2


def test_motion_to_table_votes_nay(rules: RuleSet) -> None:
    comp = make_comp({"D": 200, "R": 200}, {"D": 100}, house_vac=35)
    e = {m.id: Entry("yes" if m.party == "D" else "no") for m in comp.bodies["house"].roster}
    c = count(e, comp, stage_of(rules, "H1"))
    # A tie defeats the motion to table, so 200 of 400 is enough.
    assert (c.pro_votes, c.required, c.short, c.quorum) == ("nay", 200, 0, True)


def test_count_agrees_with_evaluate(rules: RuleSet) -> None:
    comp = make_comp({"D": 220, "R": 215}, {"D": 56, "R": 44})
    roster = comp.bodies["senate"].roster
    e = {m.id: Entry(POSITIONS[i % 7]) for i, m in enumerate(roster)}
    prep = make_prep(rules, comp)
    for gate in ("S1", "S2"):
        st = stage_of(rules, gate)
        scen, notes = to_scenario(e, prep.scenario, [st])
        assert notes and "absent are absent for every gate" in notes[0]
        g = next(
            g
            for g in evaluate(prepare_objects(rules, comp, scen)).articles[0].gates
            if g.stage == gate
        )
        c = count(e, comp, st)
        assert (g.required, g.pro_min, g.answer_present) == (
            c.required,
            c.counts["yes"],
            c.counts["present"],
        )


def test_a_second_sheet_replaces_the_first(rules: RuleSet) -> None:
    prep = make_prep(rules, make_comp({"D": 435}, {"D": 100}))
    s2 = [stage_of(rules, "S2")]
    one, _ = to_scenario({"D-001": Entry("present"), "D-002": Entry("absent")}, prep.scenario, s2)
    assert one.present_votes == {"D-001": ["S2"]} and one.absent == ["D-002"]
    two, _ = to_scenario({"D-001": Entry("yes"), "D-002": Entry("no")}, one, s2)
    assert not two.present_votes and not two.absent
    assert two.overrides == {"D-001": {"S2": 0.98}, "D-002": {"S2": 0.02}}


def test_excel_files(folder: Path, comp: Composition) -> None:
    p = folder / "sheet.csv"
    p.write_bytes("id,position,notes\r\nH1,yes,caf\u00e9\r\n".encode("cp1252"))
    assert load_sheet(p, comp, "house") == {"H1": Entry("yes", "caf\u00e9")}
    p.write_bytes(b"PK\x03\x04")
    with pytest.raises(WhipError, match="save it as CSV"):
        load_sheet(p, comp, "house")


def test_cli(folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    comp, sheet = str(folder / "comp.yaml"), folder / "sheet.csv"
    assert main(["whip", "new", comp, "--chamber", "senate", "--out", str(sheet)]) == 0
    assert main(["whip", "new", comp, "--chamber", "senate", "--out", str(sheet)]) == 2
    text = sheet.read_text().replace("AA,,,", "AA,,yes,", 1).replace("BB,,,", "BB,,absent,", 1)
    sheet.write_text(text)
    capsys.readouterr()
    assert main(["whip", "count", str(sheet), "--composition", comp, "--gate", "S2"]) == 0
    assert "1 firm of 2 needed, 1 short" in capsys.readouterr().out
    args = ["whip", "count", str(sheet), "--composition", comp, "--gate", "S2", "--format", "json"]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["absent"] == 1

    scen, out = folder / "scenario.yaml", folder / "new.yaml"
    args = ["whip", "apply", str(sheet), "--scenario", str(scen), "--chamber", "senate"]
    assert main([*args, "--out", str(folder / "sub" / "x.yaml")]) == 2
    assert main([*args, "--gate", "H1"]) == 2
    assert main([*args, "--out", str(out)]) == 0
    assert "# keep this comment" in out.read_text()
    assert load_scenario(out).absent == ["S3"]
    prep = prepare(out)
    assert not prep.warnings and prep.present_mask("senate").sum() == 2


def test_unknown_absent_member_warns(rules: RuleSet) -> None:
    prep = make_prep(rules, make_comp({"D": 435}, {"D": 100}), absent=["nobody"])
    assert any("absent names nobody" in w for w in prep.warnings)


def test_a_vacated_seat(rules: RuleSet) -> None:
    comp = make_comp({"D": 218, "R": 217}, {"D": 100})
    roster = comp.bodies["house"].roster
    e = {m.id: Entry("yes" if m.party == "D" else "no") for m in roster}
    e["R-001"] = Entry("seat vacant")
    c = count(e, comp, stage_of(rules, "H2"))
    assert (c.vacancies, c.voting, c.required, c.short) == (1, 434, 218, 0)
    _, notes = to_scenario(e, make_prep(rules, comp).scenario, [stage_of(rules, "H2")])
    assert "R-001: seat vacant is written as absent" in notes[0]
