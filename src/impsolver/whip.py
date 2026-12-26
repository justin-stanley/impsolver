# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""Whip sheets: one spreadsheet row per member, with where that member stands on one vote.

A position is about the case, not the motion. ``yes`` means the member votes to move the case
forward: nay on a motion to table or dismiss, yea on an article or on conviction. The counts are
plain arithmetic on the positions given; nothing here guesses a position.
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from .model import Chamber, Composition, Member, RuleSet, Scenario, Stage
from .roster_results import _norm, same_surname, surname
from .thresholds import has_quorum, membership_base, required_pro, tie_mode

Position = Literal[
    "yes",
    "lean yes",
    "undecided",
    "lean no",
    "no",
    "present",
    "absent",
    "seat vacant",
    "not recorded",
]
POSITIONS: tuple[Position, ...] = (
    "yes",
    "lean yes",
    "undecided",
    "lean no",
    "no",
    "present",
    "absent",
    "seat vacant",
    "not recorded",
)
# Other spellings offices use, after lower-casing and turning punctuation into spaces.
ALIASES: dict[str, Position] = {
    "y": "yes",
    "firm yes": "yes",
    "leaning yes": "lean yes",
    "ly": "lean yes",
    "u": "undecided",
    "und": "undecided",
    "undec": "undecided",
    "leaning no": "lean no",
    "ln": "lean no",
    "n": "no",
    "firm no": "no",
    "p": "present",
    "a": "absent",
    "not voting": "absent",
    "nv": "absent",
    "vacant": "seat vacant",
    "vacancy": "seat vacant",
    "": "not recorded",
    "unknown": "not recorded",
}
COLUMNS = ("id", "name", "party", "state", "district", "position", "notes")
HEADER_ALIASES = {
    "bioguide": "id",
    "bioguide id": "id",
    "member": "name",
    "status": "position",
    "vote": "position",
    "whip": "position",
    "dist": "district",
    "cd": "district",
    "note": "notes",
}
# P(PRO) that ``to_scenario`` gives each position. Placeholders the user can change.
POSITION_P: dict[Position, float] = {
    "yes": 0.98,
    "lean yes": 0.8,
    "undecided": 0.5,
    "lean no": 0.2,
    "no": 0.02,
}
NO_VOTE: tuple[Position, ...] = ("present", "absent", "seat vacant", "not recorded")
UNSETTLED: tuple[Position, ...] = ("lean yes", "undecided", "not recorded", "lean no")


class WhipError(ValueError):
    """A whip sheet that cannot be read or matched to the roster."""


@dataclass(frozen=True)
class Entry:
    position: Position
    notes: str = ""


class BlocPositions(BaseModel):
    bloc: str
    seats: int
    counts: dict[Position, int]


class UnsettledMember(BaseModel):
    id: str
    name: str
    bloc: str
    state: str
    district: int | None
    position: Position
    notes: str


class WhipCount(BaseModel):
    """Where one vote stands, from the positions on a whip sheet."""

    stage: str
    label: str
    chamber: Chamber
    pro_votes: Literal["yea", "nay"]  # how a member who supports the case votes on the motion
    counts: dict[Position, int]
    vacancies: int  # the roster's plus those marked on the sheet
    voting: int  # members expected to vote yea or nay
    required: int
    short: int  # votes still needed beyond the firm yeses
    short_with_leans: int  # the same, counting "lean yes" as yes
    reachable: bool  # whether every member not at "no" or "lean no" would be enough
    quorum: bool
    blocs: list[BlocPositions]
    unsettled: list[UnsettledMember]


def _words(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


def parse_position(text: str) -> Position:
    w = _words(text)
    for p in POSITIONS:
        if w == p:
            return p
    if w in ALIASES:
        return ALIASES[w]
    raise WhipError(f"unknown position {text.strip()!r}; use one of: {', '.join(POSITIONS)}")


def _district(text: str) -> int | None:
    t = text.strip().upper()
    if not t:
        return None
    if t in ("AL", "0", "00", "AT LARGE", "AT-LARGE"):
        return 1
    m = re.fullmatch(r"(?:[A-Z]{2}[- ]?)?(\d+)(?:\.0+)?(?:ST|ND|RD|TH)?", t)
    if not m:
        raise WhipError(f"unknown district {text.strip()!r}")
    return int(m.group(1))


def _same_name(given: str, roster: str) -> bool:
    """``given`` may be a full name in either order, or a surname alone."""
    return same_surname(given, roster) or _norm(given) == surname(roster)


def _match(row: dict[str, str], chamber: Chamber, members: list[Member]) -> Member | None:
    """The member a row means: by id, else by House seat, else by state and surname."""
    mid = row.get("id", "").strip()
    if mid:
        return next((m for m in members if m.id == mid), None)
    state = row.get("state", "").strip().upper()
    name = row.get("name", "").strip()
    found = [m for m in members if m.state == state]
    if chamber == "house" and row.get("district", "").strip():
        d = _district(row["district"])
        found = [m for m in found if m.district == d]
        # A seat that has changed hands must not pass one member's position to another.
        if name:
            found = [m for m in found if _same_name(name, m.name)]
    else:
        found = [m for m in found if name and _same_name(name, m.name)]
    return found[0] if len(found) == 1 else None


def read_sheet(text: str, comp: Composition, chamber: Chamber) -> dict[str, Entry]:
    """Read a CSV or tab-separated sheet; return positions by member id.

    Rows are matched by ``id``, or without one by House seat and surname, or by state and
    surname. Every problem is reported at once, with its line number.
    """
    text = text.lstrip("\ufeff")
    first = text.split("\n", 1)[0]
    rd = csv.reader(io.StringIO(text, newline=""), delimiter="\t" if "\t" in first else ",")
    header = [_words(h) for h in next(rd, [])]
    cols = [HEADER_ALIASES.get(h, h) for h in header]
    twice = sorted({c for c in cols if c in COLUMNS and cols.count(c) > 1})
    if twice:
        raise WhipError(f"the sheet has more than one column for {', '.join(twice)}")
    if "position" not in cols:
        raise WhipError("the sheet needs a 'position' column (yes, lean yes, undecided, ...)")
    if "id" not in cols and not {"name", "state"} <= set(cols):
        raise WhipError("the sheet needs an 'id' column, or 'name' and 'state' columns")
    members = comp.bodies[chamber].roster
    out: dict[str, Entry] = {}
    errors: list[str] = []
    for cells in rd:
        if not any(c.strip() for c in cells):
            continue
        row = dict(zip(cols, cells, strict=False))
        where = f"line {rd.line_num}"
        try:
            m = _match(row, chamber, members)
            pos = parse_position(row.get("position", ""))
        except WhipError as err:
            errors.append(f"{where}: {err}")
            continue
        if m is None:
            who = ", ".join(row[c].strip() for c in COLUMNS[:5] if row.get(c, "").strip())
            errors.append(f"{where}: no single {chamber} member of {comp.name} matches {who!r}")
        elif m.id in out:
            errors.append(f"{where}: {m.name} ({m.id}) is on the sheet twice")
        else:
            out[m.id] = Entry(pos, row.get("notes", "").strip())
    if errors:
        more = f"\n  and {len(errors) - 10} more" if len(errors) > 10 else ""
        raise WhipError("\n  ".join(["the whip sheet has problems:", *errors[:10]]) + more)
    return out


def write_sheet(
    comp: Composition, chamber: Chamber, entries: dict[str, Entry] | None = None
) -> str:
    """A CSV sheet with every member of the chamber, blank where no position is recorded."""
    entries = entries or {}
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(COLUMNS)
    for m in sorted(comp.bodies[chamber].roster, key=lambda m: (m.state, m.district or 0, m.name)):
        en = entries.get(m.id, Entry("not recorded"))
        pos = "" if en.position == "not recorded" else en.position
        w.writerow([m.id, m.name, m.party, m.state, m.district or "", pos, en.notes])
    return buf.getvalue()


def count(
    entries: dict[str, Entry],
    comp: Composition,
    stage: Stage,
    senate_tie_break: Literal["none", "pro", "con"] = "none",
) -> WhipCount:
    """Count one sheet at one gate. Members missing from the sheet are "not recorded"."""
    body = comp.bodies[stage.chamber]
    # A member the roster marks absent stays absent unless the sheet says otherwise.
    pos: dict[str, Position] = {}
    for m in body.roster:
        en = entries.get(m.id)
        if en is not None and en.position != "not recorded":
            pos[m.id] = en.position
        else:
            pos[m.id] = "absent" if m.attendance == "absent" else "not recorded"
    c = Counter(pos.values())
    # A seat marked vacant on the sheet leaves the sworn membership, as a roster vacancy does.
    vacancies = body.vacancies + c["seat vacant"]
    voting = len(body.roster) - c["present"] - c["absent"] - c["seat vacant"]
    base = membership_base(stage.rule, body.seats, vacancies)
    tie = tie_mode(stage, senate_tie_break)
    need = required_pro(stage.rule, stage.pass_direction, voting, c["present"], base, tie)
    blocs: dict[str, Counter[Position]] = {}
    for m in body.roster:
        blocs.setdefault(m.bloc, Counter())[pos[m.id]] += 1
    left = [m for m in body.roster if pos[m.id] in UNSETTLED]
    left.sort(key=lambda m: (UNSETTLED.index(pos[m.id]), m.state, m.district or 0, m.name))
    return WhipCount(
        stage=stage.id,
        label=stage.label,
        chamber=stage.chamber,
        pro_votes="yea" if stage.pass_direction == "pass" else "nay",
        counts={p: c[p] for p in POSITIONS},
        vacancies=vacancies,
        voting=voting,
        required=need,
        short=max(0, need - c["yes"]),
        short_with_leans=max(0, need - c["yes"] - c["lean yes"]),
        reachable=c["yes"] + c["lean yes"] + c["undecided"] + c["not recorded"] >= need,
        quorum=bool(has_quorum(voting + c["present"], body.seats - vacancies)),
        blocs=[
            BlocPositions(bloc=b, seats=n.total(), counts={p: n[p] for p in POSITIONS})
            for b, n in sorted(blocs.items(), key=lambda kv: (-kv[1].total(), kv[0]))
        ],
        unsettled=[
            UnsettledMember(
                id=m.id,
                name=m.name,
                bloc=m.bloc,
                state=m.state,
                district=m.district,
                position=pos[m.id],
                notes=entries[m.id].notes if m.id in entries else "",
            )
            for m in left
        ],
    )


def stage_of(rules: RuleSet, stage: str) -> Stage:
    for s in rules.stages:
        if s.id == stage:
            return s
    raise WhipError(f"unknown gate {stage!r}; known: {', '.join(s.id for s in rules.stages)}")


def to_scenario(
    entries: dict[str, Entry], scenario: Scenario, stages: list[Stage]
) -> tuple[Scenario, list[str]]:
    """The scenario with the sheet's positions as overrides, present votes and absences.

    Positions apply at ``stages``, all in one chamber. "Not recorded" leaves the scenario's own
    probability alone. An absence covers the whole chamber, since a scenario's attendance does;
    the returned notes say so when ``stages`` is a single gate.
    """
    overrides = {k: dict(v) for k, v in scenario.overrides.items()}
    present = {k: list(v) for k, v in scenario.present_votes.items()}
    absent = set(scenario.absent)
    ids = [s.id for s in stages]
    for mid, en in entries.items():
        if en.position == "not recorded":
            continue
        absent.discard(mid)
        kept = [s for s in present.get(mid, []) if s not in ids]
        if en.position == "present":
            kept += ids
        if kept:
            present[mid] = kept
        else:
            present.pop(mid, None)
        if en.position in ("absent", "seat vacant"):
            absent.add(mid)
        elif en.position != "present":
            overrides.setdefault(mid, {}).update(dict.fromkeys(ids, POSITION_P[en.position]))
    n = sum(1 for en in entries.values() if en.position == "absent")
    notes = (
        [f"{n} member(s) marked absent are absent for every gate in the {stages[0].chamber}"]
        if n
        else []
    )
    gone = sorted(mid for mid, en in entries.items() if en.position == "seat vacant")
    if gone:
        notes.append(
            f"{', '.join(gone)}: seat vacant is written as absent; to change the size of the "
            "chamber, edit the composition"
        )
    new = scenario.model_copy(
        update={"overrides": overrides, "present_votes": present, "absent": sorted(absent)}
    )
    return Scenario.model_validate(new.model_dump()), notes


def scenario_fields(scenario: Scenario) -> dict[str, object]:
    """The scenario fields :func:`to_scenario` may change, as plain data for a YAML file."""
    data = scenario.model_dump(mode="json")
    return {k: data[k] for k in ("overrides", "present_votes", "absent")}


def load_sheet(path: str | Path, comp: Composition, chamber: Chamber) -> dict[str, Entry]:
    raw = Path(path).read_bytes()
    if raw[:2] == b"PK":
        raise WhipError(f"{path} is an Excel workbook; save it as CSV first")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")  # Excel's older "CSV" on Windows
    return read_sheet(text, comp, chamber)
