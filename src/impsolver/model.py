# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""Pydantic input models. Every model is strict and forbids unknown keys."""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Chamber = Literal["house", "senate"]
Direction = Literal["pass", "fail"]
TieBreak = Literal["none", "pro", "con"]
AttendanceMode = Literal["fixed", "random"]
RuleKind = Literal["majority_of_votes_cast", "fraction_of_present", "fraction_of_membership"]
Prob = Annotated[float, Field(ge=0.0, le=1.0)]
LooseDate = Annotated[dt.date, Field(strict=False)]
STAR = "*"


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


# --------------------------------------------------------------------------- rules


class ThresholdRule(Strict):
    kind: RuleKind
    p: int = 1
    q: int = 2
    present_in_denominator: bool = True
    vacancies_reduce_base: bool = True

    @model_validator(mode="after")
    def _check(self) -> ThresholdRule:
        if self.kind != "majority_of_votes_cast" and not (0 < self.p <= self.q):
            raise ValueError(f"fraction must satisfy 0 < p <= q, got {self.p}/{self.q}")
        return self


class PresidingRule(Strict):
    if_office: str = "president"
    then: str = "chief_justice"
    otherwise: str = "president_pro_tempore_or_vp"

    def officer(self, office: str) -> str:
        return self.then if office == self.if_office else self.otherwise


class Stage(Strict):
    id: str
    chamber: Chamber
    label: str
    rule: ThresholdRule
    pass_direction: Direction
    next: list[str] = []
    terminal_on_pass: bool = False
    optional: bool = False
    presiding_officer: PresidingRule | None = None


class PathSpec(Strict):
    name: str
    start: str
    requires: str | None = None


class RuleSet(Strict):
    schema_version: Literal[1]
    jurisdiction: str
    quorum: dict[Chamber, Literal["majority_of_sworn"]]
    entry: list[str]
    paths: list[PathSpec]
    stages: list[Stage]

    @model_validator(mode="after")
    def _check(self) -> RuleSet:
        ids = [s.id for s in self.stages]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate stage ids")
        known = set(ids)
        for s in self.stages:
            for n in s.next:
                if n not in known:
                    raise ValueError(f"stage {s.id} points to unknown stage {n}")
        for e in self.entry:
            if e not in known:
                raise ValueError(f"unknown entry stage {e}")
        for p in self.paths:
            if p.start not in self.entry:
                raise ValueError(f"path {p.name} starts at {p.start}, which is not an entry stage")
        return self

    def stage(self, sid: str) -> Stage:
        for s in self.stages:
            if s.id == sid:
                return s
        raise KeyError(sid)

    def path(self, name: str) -> PathSpec:
        for p in self.paths:
            if p.name == name:
                return p
        raise KeyError(f"unknown path {name!r}; known: {[p.name for p in self.paths]}")


# --------------------------------------------------------------------- composition


class Member(Strict):
    id: str
    name: str
    party: str
    caucus: str | None = None
    state: str = "??"
    district: int | None = None
    p_pro: dict[str, Prob] = {}
    p_source: str | None = None
    ideology: float | None = None
    # A standardized external score (z-score within its source), written by ``roster
    # --member-scores``. Used only by a scenario's ``score_prior``, for members without
    # congressional history in the scenario's alignment file.
    score: float | None = None
    score_source: str | None = None
    attendance: Literal["present", "absent"] = "present"
    # Chance of missing a vote in a draw when the scenario sets ``attendance: random``.
    p_absent: Prob | None = None
    notes: str | None = None

    @property
    def bloc(self) -> str:
        return self.caucus or self.party


class Body(Strict):
    seats: int = Field(gt=0)
    vacancies: int = Field(default=0, ge=0)
    members: list[Member] | None = None
    party_shorthand: dict[str, int] | None = None

    @model_validator(mode="after")
    def _expand(self) -> Body:
        if (self.members is None) == (self.party_shorthand is None):
            raise ValueError("give exactly one of members or party_shorthand")
        if self.party_shorthand is not None:
            out: list[Member] = []
            for party, n in self.party_shorthand.items():
                if n < 0:
                    raise ValueError("party_shorthand counts must be >= 0")
                out.extend(
                    Member(id=f"{party}-{i:03d}", name=f"{party} member {i}", party=party)
                    for i in range(1, n + 1)
                )
            self.members = out
            self.party_shorthand = None
        assert self.members is not None
        if len(self.members) + self.vacancies != self.seats:
            raise ValueError(
                f"members ({len(self.members)}) + vacancies ({self.vacancies}) "
                f"!= seats ({self.seats})"
            )
        ids = [m.id for m in self.members]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate member ids: {dupes}")
        return self

    @property
    def roster(self) -> list[Member]:
        assert self.members is not None
        return self.members

    @property
    def sworn(self) -> int:
        return self.seats - self.vacancies


class Composition(Strict):
    schema_version: Literal[1]
    name: str
    as_of: LooseDate
    bodies: dict[Chamber, Body]


# ------------------------------------------------------------------------ scenario


class Target(Strict):
    name: str
    office: str


class Shift(Strict):
    label: str
    bloc: str
    delta: float
    stage: str | None = None
    article: str | None = None


class PriorRange(Strict):
    """A probability known only to lie in [low, high]: uniform in the Monte Carlo outer loop."""

    low: Prob
    high: Prob

    @model_validator(mode="after")
    def _check(self) -> PriorRange:
        if self.low > self.high:
            raise ValueError(f"range needs low <= high, got low={self.low} high={self.high}")
        return self


BetaShape = Annotated[float, Field(gt=0.0)]


class PriorBeta(Strict):
    """A probability with a Beta(a, b) distribution, given as ``{beta: [a, b]}``."""

    beta: Annotated[tuple[BetaShape, BetaShape], Field(strict=False)]

    @field_validator("beta", mode="before")
    @classmethod
    def _as_tuple(cls, v: object) -> object:
        # YAML gives a list. Older pydantic releases apply the model's strict mode to this field
        # inside a union, so convert before validation rather than rely on strict=False.
        return tuple(v) if isinstance(v, list) else v


# A party prior or override value: a number, a range {low, high} or a distribution {beta: [a, b]}.
PriorValue = Prob | PriorRange | PriorBeta


Role = Literal["pro", "con", "other"]


class PriorTemplate(Strict):
    """Named starting probabilities per role and stage, expanded into a scenario's party_priors.

    Roles rather than parties keep every template symmetric: the user maps each role to the
    parties of their composition.
    """

    schema_version: Literal[1]
    name: str
    summary: str
    roles: dict[Role, dict[str, PriorValue]]

    @model_validator(mode="after")
    def _all_roles(self) -> PriorTemplate:
        missing = [r for r in ("pro", "con", "other") if r not in self.roles]
        if missing:
            raise ValueError(f"prior template {self.name!r} is missing {', '.join(missing)}")
        return self


class DefectionPrior(Strict):
    beta: float = 1.0
    pseudo_votes: float = Field(default=20.0, gt=0)
    stages: list[str] = [STAR]


class ScorePrior(Strict):
    """Logit shift ``intercept + slope * score`` for a bloc's members without history."""

    slope: float
    intercept: float = 0.0


ALIGNMENT_CHAMBER_DEFAULT: dict[Chamber, float] = {"house": 1.0, "senate": 0.0}


class Scenario(Strict):
    schema_version: Literal[1]
    target: Target
    articles: list[str] = ["I"]
    rules: str
    composition: str
    party_priors: dict[str, dict[str, PriorValue]] = {}
    overrides: dict[str, dict[str, PriorValue]] = {}
    cutoffs: Annotated[tuple[float, float], Field(strict=False)] = (0.1, 0.9)
    rho: float = Field(default=0.6, ge=0.0, le=1.0)
    seed: int = 0
    shifts: list[Shift] = []
    committee_reports: bool = False
    # Members who answer "present" instead of voting yea or nay: member id -> stage ids, or "*" for
    # every stage. They count toward the quorum, and toward "two-thirds of those present" when the
    # rule says so, but not toward either side. Any probability they carry is ignored there.
    present_votes: dict[str, list[str]] = {}
    # Member ids absent from every vote in this scenario, on top of the roster's own absences.
    absent: list[str] = []
    alignment: str | None = None
    alignment_weight: float = Field(default=1.0, ge=0.0, le=1.0)
    # Per-chamber multiplier on alignment_weight. The Senate defaults to 0: the 2021 calibration
    # found no Senate co-defection signal (permutation p = 0.75). Set it to 1 to opt in.
    alignment_chamber_weight: dict[Chamber, Annotated[float, Field(ge=0.0, le=1.0)]] = {
        "house": 1.0,
        "senate": 0.0,
    }
    # Draw one party swing per bloc shared by both chambers, instead of one per chamber.
    national_swing: bool = False
    # Correlation of each member's latent draw between consecutive gates in a chamber. 1 reuses one
    # draw at every gate (the original design); 0 makes gates independent given the probabilities.
    gate_correlation: float = Field(default=1.0, ge=0.0, le=1.0)
    # How an exact tie on a Senate majority vote (S1, S3) is resolved. "none" keeps the plain
    # rule (a tie defeats the motion). Whether and how a presiding officer may break such a tie in
    # an impeachment trial is not settled, so this is the user's assumption to state.
    senate_tie_break: TieBreak = "none"
    # "random": in each Monte Carlo draw every present member is absent with their missed-vote
    # rate (member p_absent, then the alignment file's n_missed / n_possible, then absence_rate).
    # "fixed" keeps attendance exactly as the roster gives it.
    attendance: AttendanceMode = "fixed"
    absence_rate: Prob = 0.0
    defection_prior: DefectionPrior | None = None
    # Per bloc: move the party prior of members who have a ``score`` but no congressional history
    # (not in the alignment file) by ``intercept + slope * score`` on the logit scale.
    score_prior: dict[str, ScorePrior] = {}
    # Outer Monte Carlo draws over uncertain priors (ranges and Beta distributions). 0 turns the
    # outer loop off; simulate then uses each uncertain prior's midpoint (range) or mean (Beta).
    uncertainty_draws: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _check(self) -> Scenario:
        lo, hi = self.cutoffs
        if not (0.0 <= lo < hi <= 1.0):
            raise ValueError("cutoffs must satisfy 0 <= lo < hi <= 1")
        if not self.articles:
            raise ValueError("at least one article is required")
        # A partial alignment_chamber_weight keeps the default for chambers it does not name.
        self.alignment_chamber_weight = {
            **ALIGNMENT_CHAMBER_DEFAULT,
            **self.alignment_chamber_weight,
        }
        if self.defection_prior is not None and self.alignment is None:
            raise ValueError("defection_prior needs an alignment file with break counts")
        if self.score_prior and self.alignment is None:
            raise ValueError(
                "score_prior needs an alignment file (it decides who has congressional history)"
            )
        return self


# ----------------------------------------------------------------------- alignment


class AlignedMember(Strict):
    id: str
    name: str
    party: str
    bloc: str
    n_votes: int
    breaks: int | None
    loadings: list[float]
    # Roll calls missed ("not voting") and roll calls the member could have voted on. Optional so
    # alignment files written before these fields existed still load.
    n_missed: int | None = None
    n_possible: int | None = None

    @model_validator(mode="after")
    def _check(self) -> AlignedMember:
        if (self.n_missed is None) != (self.n_possible is None):
            raise ValueError(f"{self.id}: give both n_missed and n_possible, or neither")
        if self.n_missed is not None and not (0 <= self.n_missed <= (self.n_possible or 0)):
            raise ValueError(f"{self.id}: need 0 <= n_missed <= n_possible")
        return self

    @property
    def missed_rate(self) -> float | None:
        if self.n_missed is None or not self.n_possible:
            return None
        return self.n_missed / self.n_possible


class AlignmentBody(Strict):
    k: int
    n_contested: int
    members: list[AlignedMember]
    bloc_mean_loadings: dict[str, list[float]]
    bloc_break_rate: dict[str, float]

    @model_validator(mode="after")
    def _check(self) -> AlignmentBody:
        vecs = [m.loadings for m in self.members] + list(self.bloc_mean_loadings.values())
        for v in vecs:
            if len(v) != self.k:
                raise ValueError(f"loading vector has length {len(v)}, expected k={self.k}")
            if sum(x * x for x in v) > 1.0 + 1e-9:
                raise ValueError("loading vector has norm^2 > 1")
        return self


class Alignment(Strict):
    schema_version: Literal[1]
    encoding: Literal["unsigned_breaks"]
    source: str
    congresses: list[int]
    kappa: float
    min_shared: int
    bodies: dict[str, AlignmentBody]
    # Recency weighting of pooled congresses: a roll call in congress c has weight
    # 0.5 ** ((latest - c) / half_life). None (the default) weights every roll call equally and is
    # left out of written files, so single-congress files keep their original form.
    half_life: float | None = Field(default=None, gt=0)


# ------------------------------------------------------------------------ fixtures


class FixtureVote(Strict):
    stage: str
    article: str = "I"
    yea: int
    nay: int
    present: int = 0
    not_voting: int = 0
    expected: Literal["PASS", "FAIL", "NO_QUORUM"]
    expected_short: int | None = None
    note: str | None = None


class FixtureBody(Strict):
    seats: int
    vacancies: int = 0


class Fixture(Strict):
    schema_version: Literal[1]
    case: str
    target: Target
    date: LooseDate
    path: str = "A"
    bodies: dict[Chamber, FixtureBody]
    votes: list[FixtureVote]
    expected_complete: bool = False
    expected_ends_at: str | None = None
    sources: list[str] = []
    verified: LooseDate | None = None


class CrossedMember(Strict):
    id: str | None
    name: str
    note: str | None = None


class CrossoverBody(Strict):
    crossed: list[CrossedMember]
    # Members of the party in the history congress who cast no vote on the event (no longer
    # seated, a non-voting delegate, or recorded Not Voting). Scoring leaves them out. Leave it
    # out when it is not known; [] says that every member voted.
    not_voting: list[CrossedMember] | None = None


class CrossoverFixture(Strict):
    schema_version: Literal[1]
    case: str
    history_congress: int
    party: str
    bodies: dict[Chamber, CrossoverBody]


# ----------------------------------------------------------------------- portfolio

DateRange = Annotated[tuple[LooseDate, LooseDate], Field(strict=False)]


class ChamberCalendar(Strict):
    weekdays: list[Annotated[int, Field(ge=0, le=6)]] = [0, 1, 2, 3, 4]
    recess: list[DateRange] = []


class Calendar(Strict):
    house: ChamberCalendar = ChamberCalendar()
    senate: ChamberCalendar = ChamberCalendar()
    trial_saturdays: bool = True


class CongressCalendar(Strict):
    """The published session calendar of one year, for the calendar page."""

    schema_version: Literal[1]
    name: str
    title: str
    start: LooseDate
    end: LooseDate
    sources: list[str]
    calendar: Calendar

    @model_validator(mode="after")
    def _check(self) -> CongressCalendar:
        if self.end < self.start:
            raise ValueError("end is before start")
        for chamber in (self.calendar.house, self.calendar.senate):
            for a, b in chamber.recess:
                if b < a:
                    raise ValueError(f"recess {a} to {b} ends before it starts")
        return self


EPS = 1e-9  # tolerance for shares written as sums, such as 0.1 + 0.2 against 0.3


class ReservedFloor(Strict):
    """Competing Senate business taking ``share`` of each sitting day, ``start`` to ``end``."""

    start: LooseDate
    end: LooseDate
    share: Annotated[float, Field(gt=0.0, le=1.0)]
    label: str = ""

    @model_validator(mode="after")
    def _check(self) -> ReservedFloor:
        if self.end < self.start:
            raise ValueError(f"reserved floor time {self.label or self.start}: end is before start")
        return self


class SenateFloor(Strict):
    """How the Senate floor is shared. The defaults are one full-day trial at a time."""

    # Shares are scheduled in thousandths of a day, so 0.001 is the smallest that counts.
    floor_capacity: Annotated[float, Field(ge=0.001, le=1.0)] = 1.0
    trial_share: Annotated[float, Field(ge=0.001, le=1.0)] = 1.0
    max_concurrent_trials: int = Field(default=1, ge=1)
    committee_capacity: int | None = Field(default=None, ge=1)
    congress_end: LooseDate | None = None
    reserved: list[ReservedFloor] = []

    @model_validator(mode="after")
    def _check(self) -> SenateFloor:
        if self.trial_share > self.floor_capacity + EPS:
            raise ValueError("senate.trial_share is larger than senate.floor_capacity")
        if self.max_concurrent_trials * self.trial_share > self.floor_capacity + EPS:
            raise ValueError(
                f"senate.max_concurrent_trials {self.max_concurrent_trials} trials of "
                f"trial_share {self.trial_share} do not fit in floor_capacity "
                f"{self.floor_capacity}"
            )
        # Reserved windows may take the whole floor, alone or overlapping: trials pause there.
        return self

    def is_default(self) -> bool:
        return self == SenateFloor()


class DaysRange(Strict):
    """A low, most likely and high number of working days."""

    low: int = Field(ge=1)
    mode: int = Field(ge=1)
    high: int = Field(ge=1)

    @model_validator(mode="after")
    def _check(self) -> DaysRange:
        if not self.low <= self.mode <= self.high:
            raise ValueError("a days range needs low <= mode <= high")
        return self


class Momentum(Strict):
    """Shifts to each later trial's chance on the logit scale, applied in the policy simulation.

    ``conviction`` and ``acquittal`` are added once per earlier conviction or acquittal in the same
    draw (positive = easier). ``per_month`` is added per month from the portfolio's start to the
    trial's first day, up to ``until`` (for example the next election).
    """

    conviction: float = 0.0
    acquittal: float = 0.0
    per_month: float = 0.0
    until: LooseDate | None = None

    def is_default(self) -> bool:
        return self.conviction == 0.0 and self.acquittal == 0.0 and self.per_month == 0.0


class Succession(Strict):
    on_removal_of: str
    becomes: str | None


class PortfolioCandidate(Strict):
    id: str
    scenario: str | None = None
    p: Prob | None = None
    article: str | None = None
    house_days: int = Field(ge=1)
    senate_days: int = Field(ge=1)
    senate_days_range: DaysRange | None = None
    transmittal_days: int = Field(default=0, ge=0)
    pretrial_days: int = Field(default=0, ge=0)
    # Fixed-p candidates only: the chance the House impeaches. P is then the chance of removal,
    # so p <= p_house. Unset means the House always passes it (the policy simulation's default).
    p_house: Prob | None = None
    release: LooseDate | None = None
    deadline: LooseDate | None = None
    weight: float = Field(default=1.0, gt=0.0)
    after: list[str] = []
    excludes: list[str] = []
    senate_committee: bool = False
    committee_floor_days: int = Field(default=2, ge=0)
    succession: list[Succession] = []
    variant_of: str | None = None

    @model_validator(mode="after")
    def _check(self) -> PortfolioCandidate:
        if (self.scenario is None) == (self.p is None):
            raise ValueError(f"candidate {self.id}: give exactly one of scenario or p")
        if self.p_house is not None:
            if self.p is None:
                raise ValueError(f"candidate {self.id}: p_house needs a fixed p")
            if self.p > self.p_house:
                raise ValueError(f"candidate {self.id}: p is larger than p_house")
        r = self.senate_days_range
        if r is not None and self.senate_committee:
            raise ValueError(
                f"candidate {self.id}: senate_days_range is for floor trials; with "
                "senate_committee, senate_days is the committee's length"
            )
        if r is not None and not r.low <= self.senate_days <= r.high:
            raise ValueError(f"candidate {self.id}: senate_days must lie within senate_days_range")
        return self


class RosterChange(Strict):
    """A seat that changes hands on ``date``: ``vacate`` empties a seat, ``seat`` fills one.

    Give both to replace a member. A Senate change applies to every scenario candidate whose
    trial starts on or after ``date``; a House change applies to every scenario candidate whose
    House vote (the last day of its House phase) falls on or after ``date``.
    """

    date: LooseDate
    chamber: Chamber
    vacate: str | None = None
    seat: Member | None = None

    @model_validator(mode="after")
    def _check(self) -> RosterChange:
        if self.vacate is None and self.seat is None:
            raise ValueError("a roster change needs vacate, seat, or both")
        return self


class Portfolio(Strict):
    schema_version: Literal[1]
    start: LooseDate
    deadline: LooseDate
    house_concurrency: int = Field(default=2, ge=1)
    fatigue_delta: float = 0.0
    trial_carryover: bool = False
    p_floor: Prob = 0.05
    top: int = Field(default=3, ge=1)
    draws: int = Field(default=5000, ge=100)
    beam: int = Field(default=4096, ge=1)
    exact_limit: int = Field(default=10, ge=1)
    seed: int = 0
    calendar: Calendar = Calendar()
    senate: SenateFloor = SenateFloor()
    momentum: Momentum = Momentum()
    # Draws for the policy simulation, which runs when a candidate has senate_days_range or
    # p_house, or momentum is set. 0 turns it off.
    policy_draws: int = Field(default=2000, ge=0)
    # With the policy simulation: drop any plan in which a tried case has a smaller chance than
    # this of its trial being held in time once the House impeaches.
    on_time_target: Annotated[float, Field(gt=0.0, le=1.0)] | None = None
    roster_changes: list[RosterChange] = []
    candidates: list[PortfolioCandidate]

    @model_validator(mode="after")
    def _check(self) -> Portfolio:
        ids = [c.id for c in self.candidates]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate candidate ids")
        known = set(ids)
        for c in self.candidates:
            for ref in [*c.after, *c.excludes] + ([c.variant_of] if c.variant_of else []):
                if ref not in known:
                    raise ValueError(f"candidate {c.id} references unknown candidate {ref}")
            for s in c.succession:
                if s.on_removal_of not in known or (s.becomes and s.becomes not in known):
                    raise ValueError(f"candidate {c.id} has a succession rule with unknown ids")
        if self.deadline < self.start:
            raise ValueError("deadline is before start")
        end = self.senate.congress_end
        if end is not None and end < self.start:
            raise ValueError("senate.congress_end is before start")
        # A window outside the planning window touches no trial; most likely a typo in a year.
        last = None if self.trial_carryover else self.deadline
        if end is not None:
            last = end if last is None else min(last, end)
        for r in self.senate.reserved:
            if r.end < self.start or (last is not None and r.start > last):
                raise ValueError(
                    f"reserved floor time {r.label or r.start} ({r.start} to {r.end}) lies "
                    f"outside the planning window ({self.start} to {last or 'open'})"
                )
        return self
