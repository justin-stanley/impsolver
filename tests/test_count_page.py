# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""The count page: its browser arithmetic must agree with whip.py on the same sheets."""

from __future__ import annotations

import json
import random
import re
import shutil
import subprocess
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from impsolver.backtest import BUILTIN_FIXTURES
from impsolver.cli import main
from impsolver.count_page import page_data, render, script_json
from impsolver.loader import load_composition, load_fixture
from impsolver.model import Composition, RuleSet
from impsolver.whip import (
    ALIASES,
    POSITIONS,
    Entry,
    WhipError,
    count,
    read_sheet,
    stage_of,
    write_sheet,
)
from tests.conftest import REPO, make_comp

CORE = str(resources.files("impsolver") / "data" / "web" / "count-core.js")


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
        [node, "-e", code], input=json.dumps(data), capture_output=True, text=True, check=True,
        encoding="utf-8",
    )  # fmt: skip
    return json.loads(out.stdout)


@pytest.fixture(scope="module")
def us119() -> Composition:
    return load_composition(REPO / "compositions" / "us-119.yaml")


def test_counts_agree(rules: RuleSet, us119: Composition) -> None:
    rng = random.Random(4)
    small = make_comp({"D": 200, "R": 200}, {"D": 51, "R": 48}, house_vac=35, senate_vac=1)
    comps = {"us": us119, "small": small}
    cases, want = [], []
    for name, comp in comps.items():
        for gate in ("H1", "H2", "S1", "S2", "S3"):
            st = stage_of(rules, gate)
            roster = comp.bodies[st.chamber].roster
            for _ in range(12):
                w = [rng.random() ** 3 for _ in POSITIONS]
                e = {
                    m.id: Entry(rng.choices(POSITIONS, w)[0]) for m in roster if rng.random() < 0.9
                }
                cases.append([name, gate, {k: {"position": v.position} for k, v in e.items()}])
                r = count(e, comp, st)
                want.append(
                    [r.counts, r.vacancies, r.voting, r.required, r.short, r.short_with_leans]
                    + [r.reachable, r.quorum, {b.bloc: b.counts for b in r.blocs}]
                )
    got = _node(
        "return d.cases.map(([n,g,e])=>{const p=d.pages[n],gate=p.gates.find(x=>x.id===g);"
        "const r=c.countGate(gate,p.bodies[gate.chamber],e);return [r.counts,r.vacancies,r.voting,"
        "r.required,r.short,r.short_with_leans,r.reachable,r.quorum,r.blocs];})",
        {"cases": cases, "pages": {k: page_data(v, rules) for k, v in comps.items()}},
    )
    assert got == want


def test_historical_roll_calls(rules: RuleSet) -> None:
    """Every recorded vote in the fixtures falls on the same side of the page's line."""
    cases, want = [], []
    for f in sorted(p for p in BUILTIN_FIXTURES.iterdir() if p.name.endswith(".yaml")):
        fx = load_fixture(f)
        for v in fx.votes:
            st = stage_of(rules, v.stage)
            body = fx.bodies[st.chamber]
            pro, con = (v.yea, v.nay) if st.pass_direction == "pass" else (v.nay, v.yea)
            n = {"yes": pro, "no": con, "present": v.present, "absent": v.not_voting}
            comp = {"seats": body.seats, "vacancies": body.vacancies, "n": n}
            gate = {"rule": st.rule.model_dump(), "pass_direction": st.pass_direction}
            cases.append([gate, comp])
            carried = 3 * pro >= 2 * (pro + con + v.present) if v.stage == "S2" else pro > con
            want.append(carried if st.pass_direction == "pass" else pro >= con)
    got = _node(
        "return d.map(([g,b])=>{const e={},members=[];for(const [p,n] of Object.entries(b.n))"
        "for(let i=0;i<n;i++){const id=p+i;members.push({id,bloc:'x'});e[id]={position:p};}"
        "const r=c.countGate(g,{seats:b.seats,vacancies:b.vacancies,members},e);"
        "return r.short===0;})",
        cases,
    )
    assert len(cases) >= 85 and got == want


SHEETS = [
    "id,position,notes\nM001153,yes,\"a \"\"b\"\", c\"\nC001035,Lean-No,\n",
    "\ufeffMember\tState\tStatus\r\nLisa Murkowski\tak\tLY\r\nCollins\tME\tund.\r\n\r\n",
    "name,state,vote,note\nSen. Angus King Jr.,ME,y,x\nVan Hollen,MD,nv,\nChris Van Hollen,MD,y,\n",
    "id,status,vote\nX,y,n\n",
    "id,name\nM001153,x\n",
    "name,position\nMurkowski,yes\n",
    "id,position\nM001153,perhaps\nnobody,yes\nC001035,yes\nC001035,no\n",
    "id,position\nM001153\nC001035,\n",
    "id,position,notes\nM001153,yes,\"two\nlines\"\nzz,no,\n",
    "name,state,position\nSmith,XX,yes\n\"KING, Angus\",ME,no\n",
]  # fmt: skip


@pytest.mark.parametrize("text", SHEETS)
def test_sheets_agree(rules: RuleSet, us119: Composition, text: str) -> None:
    got = _node(
        "try{const r=c.readSheet(d.text,'senate',d.members,'us-119');return r;}"
        "catch(e){return {fatal:e.message};}",
        {"text": text, "members": page_data(us119, rules)["bodies"]["senate"]["members"]},
    )
    try:
        want = {k: vars(v) for k, v in read_sheet(text, us119, "senate").items()}
        assert got == {"entries": want, "errors": []}
    except WhipError as err:
        if "fatal" in got:
            assert got["fatal"] == str(err)
        else:  # the page keeps the good rows and lists the same problems
            assert str(err).split("\n  ")[1:] == got["errors"]


def test_house_sheets_and_writing_agree(rules: RuleSet, us119: Composition) -> None:
    house = us119.bodies["house"].roster
    rows = ["name,state,district,position"]
    for i, m in enumerate(house):
        last, _, first = m.name.partition(", ")
        name = [m.name, last, f"{first.split(',')[0]} {last}"][i % 3]
        dist = [str(m.district), f"{m.state}-{m.district:02d}", f"{m.district}.0"][i % 3]
        rows.append(f'"{name}",{m.state},{dist},{POSITIONS[i % 8]}')
    text = "\n".join(rows)
    want = read_sheet(text, us119, "house")
    assert len(want) == len(house)
    want["B001323"] = Entry("yes", 'a, "b"')
    got = _node(
        "const r=c.readSheet(d.text,'house',d.members,'x');"
        "r.entries.B001323={position:'yes',notes:'a, \"b\"'};"
        "return [r.errors,Object.keys(r.entries).length,c.writeSheet(d.members,r.entries)];",
        {"text": text, "members": page_data(us119, rules)["bodies"]["house"]["members"]},
    )
    assert got == [[], len(house), write_sheet(us119, "house", want)]


def test_same_words(rules: RuleSet) -> None:
    text = Path(CORE).read_text(encoding="utf-8")
    assert _node("return c.POSITIONS", None) == list(POSITIONS)
    got = _node("return d.map(c.parsePosition)", list(ALIASES))
    assert got == list(ALIASES.values())
    assert "document" not in text and "fetch" not in text


def test_page_is_self_contained(rules: RuleSet) -> None:
    comp = make_comp({"D": 435}, [{"id": "S1", "name": "</script><b>{{js}}", "party": "D"}])
    page = render(comp, rules, source="<i>from</i> {{data}}")
    assert "default-src 'none'" in page and "connect-src" not in page
    assert "</script><b>" not in page and "<i>from" not in page
    assert "{{js}}" in page and "{{data}}" in page  # supplied text is not expanded
    assert not re.search(r'(?:src|href)="(?!https://github\.com/justin-stanley/)', page)
    assert "\u2028" not in script_json("\u2028") and json.loads(script_json("<\u2028")) == "<\u2028"


def test_cli(tmp_path: Path) -> None:
    out = tmp_path / "count.html"
    comp = str(REPO / "compositions" / "shorthand-119.yaml")
    assert main(["whip", "page", comp, "--out", str(out)]) == 0
    assert main(["whip", "page", comp, "--out", str(out)]) == 2
    assert out.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")
