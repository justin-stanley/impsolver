# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""Minimal changes that would make every chosen gate pass (greedy and ILP)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt
import pulp

from .deterministic import default_path
from .model import Chamber, Member, Stage
from .paths import path_for
from .prepare import Prepared
from .results import FlipMember, FlipResult
from .thresholds import has_quorum, membership_base, pro_wins, tie_mode

ABSENCE_NOTE = "absences are procedural sensitivity, not a recommendation"
CHANGE_WEIGHT = 10_000.0
TIE_EPS = 1e-6
# Secondary flip costs are at most 1, so this makes a flip beat an absence at equal counts.
ABSENCE_PENALTY = 2.0
GATE_STANCE_COST = 1e-3


class FlipError(Exception):
    pass


# PuLP 4 creates variables through the problem, returns solve statistics instead of a status code
# and no longer bundles CBC (PULP_CBC_CMD is gone; the pulp[cbc] extra installs it). PuLP 2.9 does
# none of this. These three helpers are the only version-specific code.


def _binary(prob: pulp.LpProblem, name: str) -> pulp.LpVariable:
    """A 0/1 variable owned by ``prob``."""
    add: Any = getattr(prob, "add_variable", None)
    if add is None:  # pragma: no cover - PuLP 2.9 builds free-standing variables
        add = pulp.LpVariable
    var: pulp.LpVariable = add(name, cat="Binary")
    return var


def _cbc(time_limit: float | None = None, warm: bool = False) -> Any:
    """A silent CBC solver: the one bundled with PuLP < 4, else ``COIN_CMD`` (``pulp[cbc]``).

    ``time_limit`` (seconds of CPU time) and ``warm`` (start from the variables' initial values)
    are for ``portfolio --solver mip``; the flip ILP uses neither. The limit counts CPU time, not
    elapsed time: CBC's wall clock can run fast (one run reported 120 s "wallclock" after 2.5 s),
    which stops the search early. CBC runs on one thread here.
    """
    kw: dict[str, Any] = {"msg": False, "gapRel": 0.0}
    if warm:
        kw["warmStart"] = True
    if time_limit is not None:
        kw["timeLimit"] = time_limit
        kw["timeMode"] = "cpu"
    bundled = getattr(pulp, "PULP_CBC_CMD", None)
    if bundled is not None:  # PuLP < 4
        solver = bundled(**kw)
    else:
        coin: Any = pulp.COIN_CMD  # untyped in PuLP 4
        solver = coin(**kw)
    if not solver.available():
        raise FlipError(
            "the ILP needs the CBC solver: reinstall with `pip install 'pulp[cbc]'`, "
            "put `cbc` on PATH, or use --greedy"
        )
    return solver


def _optimal(solved: Any) -> bool:
    """Whether ``LpProblem.solve`` returned a proven optimum.

    PuLP 4 returns an ``LpSolveStats``; older releases return the integer status (1 is optimal).
    PuLP 4 also reports CBC's "Optimal (within gap tolerance)" as ``GapLimit``, which PuLP 2.9
    called optimal. impsolver runs CBC with a zero relative gap, so the change count
    (``CHANGE_WEIGHT`` apart) is exact. Choices that differ only by ``TIE_EPS`` sit within CBC's
    numerical tolerances and can differ between CBC builds.
    """
    if not hasattr(solved, "status"):  # PuLP < 4
        return int(solved) == 1
    ok = (pulp.LpSolveStatus.Optimal, pulp.LpSolveStatus.GapLimit)
    return bool(solved.has_solution) and solved.status in ok


Cap = tuple[str | None, str]  # (chamber, or None for both chambers together; bloc)


def parse_constraints(specs: list[str]) -> dict[Cap, int]:
    """Parse ``BLOC<=N`` (both chambers together) and ``house:BLOC<=N`` / ``senate:BLOC<=N``.

    Keys are ``(chamber, bloc)`` with chamber ``None`` for a combined cap. When the same cap
    appears twice, the tightest bound wins.
    """
    out: dict[Cap, int] = {}
    for s in specs:
        m = re.fullmatch(
            r"\s*(?:(house|senate)\s*:\s*)?([A-Za-z0-9_\-]+)\s*<=\s*(\d+)\s*", s, re.IGNORECASE
        )
        if not m:
            raise FlipError(f"bad constraint {s!r}; expected BLOC<=N or house:BLOC<=N")
        ch = m.group(1).lower() if m.group(1) else None
        key, n = (ch, m.group(2)), int(m.group(3))
        out[key] = min(n, out.get(key, n))
    return out


def _cap_name(key: Cap) -> str:
    return f"{key[0]}:{key[1]}" if key[0] else key[1]


def _capped(caps: dict[Cap, int], used: dict[Cap, int], chamber: str, bloc: str) -> bool:
    """True when one more change in ``bloc`` and ``chamber`` would break a cap."""
    return any(k in caps and used.get(k, 0) >= caps[k] for k in ((None, bloc), (chamber, bloc)))


@dataclass
class _ChamberData:
    chamber: Chamber
    stages: list[Stage]
    members: list[Member]  # present members only
    p: npt.NDArray[np.float64]  # [gate, member]
    base: npt.NDArray[np.bool_]  # [gate, member], baseline PRO
    seats: int
    vacancies: int
    answers: npt.NDArray[np.bool_]  # [gate, member], answering "present"
    tie: str = "none"


def _chamber_data(prep: Prepared, article: str, stages: list[Stage]) -> list[_ChamberData]:
    hi = prep.scenario.cutoffs[1]
    out: list[_ChamberData] = []
    for chamber in ("house", "senate"):
        sts = [s for s in stages if s.chamber == chamber]
        if not sts:
            continue
        body = prep.comp.bodies[chamber]
        mask = prep.present_mask(chamber)
        members = [m for m, k in zip(body.roster, mask, strict=True) if k]
        p = np.vstack([prep.probs(chamber, s.id, article)[mask] for s in sts])
        answers = np.vstack([prep.answers_present_mask(chamber, s.id)[mask] for s in sts])
        out.append(
            _ChamberData(
                chamber,
                sts,
                members,
                p,
                (p >= hi) & ~answers,
                body.seats,
                body.vacancies,
                answers,
                prep.scenario.senate_tie_break,
            )
        )
    return out


def _wins(st: Stage, g: int, pro: int, d: _ChamberData) -> bool:
    """Whether ``pro`` PRO votes carry gate ``g`` of ``d`` with nobody else absent."""
    base = membership_base(st.rule, d.seats, d.vacancies)
    n = len(d.members)
    answer = int(d.answers[g].sum())
    if not has_quorum(n, d.seats - d.vacancies):
        return False
    tie = tie_mode(st, d.tie)  # type: ignore[arg-type]
    con = n - answer - pro
    return bool(pro_wins(st.rule, st.pass_direction, pro, con, answer, base, tie))


def _target_stages(prep: Prepared, path_name: str | None, gate: str | None) -> list[Stage]:
    path = path_for(prep.rules, prep.scenario, path_name or default_path(prep))
    if gate is None:
        return list(path.stages)
    for st in path.all_stages:
        if st.id == gate:
            return [st]
    raise FlipError(f"gate {gate} is not on path {path.name}")


def find_flips(
    prep: Prepared,
    article: str | None = None,
    path_name: str | None = None,
    gate: str | None = None,
    method: str = "ilp",
    constraints: list[str] | None = None,
    exclude: list[str] | None = None,
    allow_absence: bool = False,
    absence_cost: float = 1.0,
    per_gate_stance: bool = False,
) -> FlipResult:
    """Fewest stance changes that make every target gate pass.

    Args:
        prep: A prepared scenario.
        article: Article to solve; defaults to the first.
        path_name: ``"A"`` or ``"B"``.
        gate: Solve one gate only (for example ``"S2"``); defaults to every required gate.
        method: ``"ilp"`` (exact, default) or ``"greedy"``.
        constraints: Caps such as ``"R<=5"`` (both chambers together) or ``"senate:R<=5"``;
            the tightest bound per cap wins.
        exclude: Member ids that may not change.
        allow_absence: Also consider members being absent (ILP only). Reported as procedural
            sensitivity, never as a recommendation.
        absence_cost: Cost of an absence relative to a flip.
        per_gate_stance: Let a member's stance differ between gates.
    """
    art = article or prep.scenario.articles[0]
    if art not in prep.scenario.articles:
        raise FlipError(f"unknown article {art}")
    stages = _target_stages(prep, path_name, gate)
    caps = parse_constraints(constraints or [])
    excl = set(exclude or [])
    if allow_absence and method != "ilp":
        raise FlipError("--allow-absence needs the ILP (drop --greedy)")
    data = _chamber_data(prep, art, stages)
    gate_ids = [s.id for s in stages]
    ids = {m.id for d in data for m in d.members}
    all_ids = {m.id for b in prep.comp.bodies.values() for m in b.roster}
    blocs: set[Cap] = {(None, m.bloc) for d in data for m in d.members}
    blocs |= {(d.chamber, m.bloc) for d in data for m in d.members}
    missing = sorted(excl - all_ids)
    if missing:
        raise FlipError(f"--exclude: unknown member id(s) {', '.join(missing)}")
    absent = sorted(excl & (all_ids - ids))
    if absent:
        prep.warnings.append(f"--exclude: {', '.join(absent)} not voting in the gates solved")
    bad_caps = sorted(set(caps) - blocs)
    if bad_caps:
        names = ", ".join(_cap_name(k) for k in sorted(bad_caps, key=_cap_name))
        raise FlipError(f"constraint: unknown bloc(s) {names} in the gates solved")

    already = all(
        _wins(st, g, int(d.base[g].sum()), d) for d in data for g, st in enumerate(d.stages)
    )
    if already:
        return FlipResult(
            article=art,
            gates=gate_ids,
            method="ilp" if method == "ilp" else "greedy",
            status="ALREADY_PASSING",
            n_flips=0,
            n_absences=0,
            members=[],
        )
    if method == "ilp":
        return _ilp(art, gate_ids, data, caps, excl, allow_absence, absence_cost, per_gate_stance)
    return _greedy(art, gate_ids, data, caps, excl)


def _greedy(
    art: str, gate_ids: list[str], data: list[_ChamberData], caps: dict[Cap, int], excl: set[str]
) -> FlipResult:
    chosen: list[FlipMember] = []
    used: dict[Cap, int] = {}
    for d in data:
        flipped: set[int] = set()
        for g, st in enumerate(d.stages):
            while True:
                pro = int(d.base[g].sum()) + sum(
                    1 for i in flipped if not d.base[g, i] and not d.answers[g, i]
                )
                if _wins(st, g, pro, d):
                    break
                best: int | None = None
                for i in np.argsort(1.0 - d.p[g], kind="stable"):
                    i = int(i)
                    m = d.members[i]
                    if d.base[g, i] or d.answers[g, i] or i in flipped or m.id in excl:
                        continue
                    if _capped(caps, used, d.chamber, m.bloc):
                        continue
                    best = i
                    break
                if best is None:
                    return FlipResult(
                        article=art,
                        gates=gate_ids,
                        method="greedy",
                        status="INFEASIBLE",
                        n_flips=0,
                        n_absences=0,
                        members=[],
                    )
                flipped.add(best)
                for k in ((None, d.members[best].bloc), (d.chamber, d.members[best].bloc)):
                    used[k] = used.get(k, 0) + 1
        for i in sorted(flipped, key=lambda i: d.members[i].id):
            m = d.members[i]
            chosen.append(
                FlipMember(
                    chamber=d.chamber,
                    id=m.id,
                    name=m.name,
                    bloc=m.bloc,
                    p=float(d.p[:, i].min()),
                    action="flip",
                    gates=[
                        st.id
                        for g, st in enumerate(d.stages)
                        if not d.base[g, i] and not d.answers[g, i]
                    ],
                )
            )
    return FlipResult(
        article=art,
        gates=gate_ids,
        method="greedy",
        status="OK",
        n_flips=len(chosen),
        n_absences=0,
        members=chosen,
    )


def _ilp(
    art: str,
    gate_ids: list[str],
    data: list[_ChamberData],
    caps: dict[Cap, int],
    excl: set[str],
    allow_absence: bool,
    absence_cost: float,
    per_gate: bool,
) -> FlipResult:
    prob = pulp.LpProblem("flips", pulp.LpMinimize)
    objective: list[pulp.LpAffineExpression] = []
    bloc_terms: dict[Cap, list[pulp.LpAffineExpression]] = {}
    records: list[
        tuple[
            _ChamberData,
            int,
            dict[int, pulp.LpVariable],
            pulp.LpVariable | None,
            pulp.LpVariable | None,
        ]
    ] = []
    rank = 0
    for ci, d in enumerate(data):
        n_g, n_m = d.base.shape
        pro_terms: list[list[pulp.LpAffineExpression | pulp.LpVariable | int]] = [
            [] for _ in range(n_g)
        ]
        absent_terms: list[pulp.LpVariable] = []
        for i, m in enumerate(d.members):
            frozen = m.id in excl
            xg: dict[int, pulp.LpVariable] = {}
            y: pulp.LpVariable | None = None
            a: pulp.LpVariable | None = None
            needs = [g for g in range(n_g) if not d.base[g, i] and not d.answers[g, i]]
            if needs and not frozen:
                if per_gate:
                    y = _binary(prob, f"y_{ci}_{i}")
                    for g in needs:
                        xg[g] = _binary(prob, f"x_{ci}_{g}_{i}")
                        prob += xg[g] <= y
                        objective.append(GATE_STANCE_COST * xg[g])  # no needless gate flips
                else:
                    y = _binary(prob, f"x_{ci}_{i}")
                    for g in needs:
                        xg[g] = y
                if allow_absence and len(needs) == n_g:
                    a = _binary(prob, f"a_{ci}_{i}")
                    prob += y + a <= 1
                    absent_terms.append(a)
            for g in range(n_g):
                pro_terms[g].append(1 if d.base[g, i] else (xg[g] if g in xg else 0))
            rank += 1
            if y is not None:
                cost = float(np.mean(1.0 - d.p[needs, i]))
                objective.append((CHANGE_WEIGHT + cost + TIE_EPS * rank) * y)
                for k in ((None, m.bloc), (d.chamber, m.bloc)):
                    bloc_terms.setdefault(k, []).append(1 * y)
            if a is not None:
                objective.append(
                    (CHANGE_WEIGHT * absence_cost + ABSENCE_PENALTY + TIE_EPS * rank) * a
                )
                for k in ((None, m.bloc), (d.chamber, m.bloc)):
                    bloc_terms.setdefault(k, []).append(1 * a)
            records.append((d, i, xg, y, a))
        n_absent = pulp.lpSum(absent_terms) if absent_terms else 0
        sworn = d.seats - d.vacancies
        prob += n_m - n_absent >= sworn // 2 + 1
        for g, st in enumerate(d.stages):
            pro = pulp.lpSum(pro_terms[g])
            answer = int(d.answers[g].sum())
            in_chamber = n_m - n_absent
            voting = in_chamber - answer
            rule = st.rule
            if rule.kind == "majority_of_votes_cast":
                tie = tie_mode(st, d.tie)  # type: ignore[arg-type]
                tie_to_pro = (st.pass_direction == "fail") if tie == "none" else (tie == "pro")
                prob += 2 * pro - voting >= (0 if tie_to_pro else 1)
            elif st.pass_direction != "pass":
                raise FlipError(f"ILP does not support fail-direction fraction gate {st.id}")
            elif rule.kind == "fraction_of_present":
                counted = in_chamber if rule.present_in_denominator else voting
                prob += rule.q * pro >= rule.p * counted
            else:
                prob += rule.q * pro >= rule.p * membership_base(rule, d.seats, d.vacancies)
    for key, terms in bloc_terms.items():
        if key in caps:
            prob += pulp.lpSum(terms) <= caps[key]
    prob += pulp.lpSum(objective)
    if not _optimal(prob.solve(_cbc())):
        return FlipResult(
            article=art,
            gates=gate_ids,
            method="ilp",
            status="INFEASIBLE",
            n_flips=0,
            n_absences=0,
            members=[],
        )
    chosen: list[FlipMember] = []
    n_abs = 0
    for d, i, xg, y, a in records:
        m = d.members[i]
        if y is not None and (y.value() or 0) > 0.5:
            gates = [d.stages[g].id for g, v in xg.items() if (v.value() or 0) > 0.5]
            chosen.append(
                FlipMember(
                    chamber=d.chamber,
                    id=m.id,
                    name=m.name,
                    bloc=m.bloc,
                    p=float(d.p[list(xg), i].min()),
                    action="flip",
                    gates=gates,
                )
            )
        if a is not None and (a.value() or 0) > 0.5:
            n_abs += 1
            chosen.append(
                FlipMember(
                    chamber=d.chamber,
                    id=m.id,
                    name=m.name,
                    bloc=m.bloc,
                    p=float(d.p[:, i].min()),
                    action="absent",
                    gates=[s.id for s in d.stages],
                )
            )
    return FlipResult(
        article=art,
        gates=gate_ids,
        method="ilp",
        status="OK",
        n_flips=sum(1 for c in chosen if c.action == "flip"),
        n_absences=n_abs,
        members=chosen,
        note=ABSENCE_NOTE if n_abs else None,
    )
