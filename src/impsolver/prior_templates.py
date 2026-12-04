# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""Prior templates: named starting probabilities per role, expanded into a scenario file.

A template gives P(member votes PRO) for three roles (``pro``, ``con`` and ``other``) per stage.
The user maps each role to parties; the template never names a party or a target.
"""

from __future__ import annotations

from pathlib import Path

from .loader import DATA, LoadError, load_model
from .model import PriorBeta, PriorRange, PriorTemplate, PriorValue, Role
from .templates import SCENARIO

BUILTIN_PRIOR_TEMPLATES = DATA / "prior_templates"
ROLES: tuple[Role, ...] = ("pro", "con", "other")
WIDEN = 0.1  # --uncertain turns each single number p into the range [p - 0.1, p + 0.1]
UNCERTAINTY_DRAWS = 200

# The party_priors block of the scenario starter file, replaced when a template is used.
_DEFAULT_BLOCK = """party_priors:
  D: {"*": 0.90}
  I: {"*": 0.85}
  R: {"*": 0.30, H1: 0.40}
"""


class PriorTemplateError(ValueError):
    pass


def builtin_names() -> list[str]:
    return sorted(p.stem for p in BUILTIN_PRIOR_TEMPLATES.glob("*.yaml"))


def load_prior_template(ref: str) -> PriorTemplate:
    """A built-in template name (``contested``) or a path to a template YAML file."""
    path = Path(ref)
    if path.suffix in (".yaml", ".yml", ".json"):
        return load_model(PriorTemplate, path)
    builtin = BUILTIN_PRIOR_TEMPLATES / f"{ref}.yaml"
    if not builtin.exists():
        raise LoadError(
            f"unknown prior template {ref!r}; known: {', '.join(builtin_names())} "
            "(or give a path to a .yaml file)"
        )
    return load_model(PriorTemplate, builtin)


def widen(v: PriorValue) -> PriorValue:
    """A single number becomes a range of +/- WIDEN, clipped to [0, 1]; ranges and betas stay."""
    if isinstance(v, PriorRange | PriorBeta):
        return v
    return PriorRange(low=round(max(0.0, v - WIDEN), 4), high=round(min(1.0, v + WIDEN), 4))


def uncertain(t: PriorTemplate) -> PriorTemplate:
    roles = {r: {k: widen(v) for k, v in table.items()} for r, table in t.roles.items()}
    return t.model_copy(update={"roles": roles})


def is_uncertain(t: PriorTemplate) -> bool:
    return any(
        isinstance(v, PriorRange | PriorBeta) for tb in t.roles.values() for v in tb.values()
    )


def _num(x: float) -> str:
    return f"{x:.2f}" if round(x, 2) == x else f"{x:g}"


def fmt_value(v: PriorValue) -> str:
    if isinstance(v, PriorRange):
        return f"{{low: {_num(v.low)}, high: {_num(v.high)}}}"
    if isinstance(v, PriorBeta):
        return f"{{beta: [{v.beta[0]:g}, {v.beta[1]:g}]}}"
    return _num(v)


def fmt_table(table: dict[str, PriorValue]) -> str:
    keys = sorted(table, key=lambda k: (k != "*", k))  # "*" first, then stages in order
    return (
        "{"
        + ", ".join(
            f"{chr(34) + k + chr(34) if k == '*' else k}: {fmt_value(table[k])}" for k in keys
        )
        + "}"
    )


def assign_roles(pro: list[str], con: list[str], other: list[str]) -> dict[str, Role]:
    """Map each party to its role. Every role but ``other`` needs at least one party."""
    parties: dict[str, Role] = {}
    for role, names in zip(ROLES, (pro, con, other), strict=True):
        for name in names:
            for party in (p.strip() for p in name.split(",")):
                if not party:
                    continue
                if party in parties and parties[party] != role:
                    raise PriorTemplateError(
                        f"party {party} is given two roles: {parties[party]} and {role}"
                    )
                parties[party] = role
    for role in ("pro", "con"):
        if role not in parties.values():
            raise PriorTemplateError(f"--priors needs at least one --{role} party")
    return parties


def party_priors_block(t: PriorTemplate, parties: dict[str, Role]) -> str:
    mapping = "; ".join(
        f"{role}: {', '.join(sorted(p for p, r in parties.items() if r == role))}"
        for role in ROLES
        if role in parties.values()
    )
    lines = [
        f'# From prior template "{t.name}" ({mapping}). PLACEHOLDER numbers: edit them.',
        "party_priors:",
    ]
    lines += [f"  {party}: {fmt_table(t.roles[parties[party]])}" for party in sorted(parties)]
    if is_uncertain(t):
        lines.append(
            f"uncertainty_draws: {UNCERTAINTY_DRAWS}           "
            "# the priors are ranges: simulate reports a 5-95% interval"
        )
    return "\n".join(lines) + "\n"


def scenario_text(t: PriorTemplate, parties: dict[str, Role]) -> str:
    """The scenario starter file with its party_priors taken from a template."""
    assert SCENARIO.count(_DEFAULT_BLOCK) == 1, (
        "scenario starter file changed; update _DEFAULT_BLOCK"
    )
    return SCENARIO.replace(_DEFAULT_BLOCK, party_priors_block(t, parties))


def render_template(t: PriorTemplate) -> str:
    stages = sorted({k for tb in t.roles.values() for k in tb}, key=lambda k: (k != "*", k))
    head = f"{t.name}: {' '.join(t.summary.split())}"
    width = max(len(fmt_value(v)) for tb in t.roles.values() for v in tb.values())
    width = max(width, max(len(s) for s in stages))
    rows = ["role   " + " ".join(f"{s:{width}}" for s in stages)]
    for role in ROLES:
        cells = [fmt_value(t.roles[role][s]) if s in t.roles[role] else "-" for s in stages]
        rows.append(f"{role:6} " + " ".join(f"{c:{width}}" for c in cells))
    note = '"*" applies to every stage without its own entry.'
    return "\n".join([head, "", *rows, "", note])


def render_list() -> str:
    templates = [load_prior_template(n) for n in builtin_names()]
    w = max(len(t.name) for t in templates)
    rows = [f"{t.name:{w}}  {' '.join(t.summary.split())}" for t in templates]
    return "\n".join(
        [
            *rows,
            "",
            "impsolver priors NAME shows one; "
            "impsolver init scenario --priors NAME --pro P --con P uses one.",
        ]
    )
