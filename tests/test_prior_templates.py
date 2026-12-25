# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""Prior templates and `impsolver init scenario --priors`."""

import json
import re
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from impsolver.cli import main
from impsolver.loader import builtin_rules, load_rules
from impsolver.model import PriorRange, PriorTemplate, Scenario
from impsolver.prior_templates import (
    BUILTIN_PRIOR_TEMPLATES,
    builtin_names,
    load_prior_template,
    uncertain,
)
from impsolver.templates import TEMPLATES

NAMES = ["bipartisan", "contested", "few-crossovers", "party-line", "unknown"]


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    rc = main(list(args))
    out = capsys.readouterr()
    return rc, out.out, out.err


def test_builtin_templates_load_and_use_known_stages() -> None:
    assert builtin_names() == NAMES
    stages = {s.id for s in load_rules(builtin_rules("us-federal")).stages} | {"*"}
    for name in NAMES:
        t = load_prior_template(name)
        assert t.name == name and set(t.roles) == {"pro", "con", "other"}
        assert all(set(table) <= stages and "*" in table for table in t.roles.values())


def test_templates_name_roles_not_parties() -> None:
    # Neutrality: a template never names a party; the user maps roles to parties.
    for path in BUILTIN_PRIOR_TEMPLATES.glob("*.yaml"):
        data = YAML(typ="safe", pure=True).load(path.read_text())
        assert set(data["roles"]) == {"pro", "con", "other"}
        text = path.read_text()
        assert "PLACEHOLDER" in text
        assert not re.search(r"\b(Democrat|Republican|Independent)", text)


def test_template_needs_all_roles() -> None:
    with pytest.raises(ValueError, match="missing other"):
        PriorTemplate.model_validate(
            {"schema_version": 1, "name": "x", "summary": "x", "roles": {"pro": {}, "con": {}}}
        )


def test_contested_reproduces_the_starter_file(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, _ = run(
        capsys, "init", "scenario", "--priors", "contested", "--pro", "D", "--con", "R",
        "--other", "I",
    )  # fmt: skip
    lines = out.splitlines(keepends=True)
    comment = '# From prior template "contested" (pro: D; con: R; other: I).'
    assert rc == 0 and sum(ln.startswith(comment) for ln in lines) == 1
    assert "".join(ln for ln in lines if not ln.startswith(comment)) == TEMPLATES["scenario"]


def test_init_with_priors_validates(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    comp, scen = tmp_path / "composition.yaml", tmp_path / "scenario.yaml"
    assert run(capsys, "init", "composition", "--out", str(comp))[0] == 0
    rc, _, _ = run(
        capsys, "init", "scenario", "--priors", "party-line", "--pro", "R",
        "--con", "D,I", "--out", str(scen),
    )  # fmt: skip
    assert rc == 0
    s = Scenario.model_validate(YAML(typ="safe", pure=True).load(scen.read_text()))
    assert s.party_priors == {"D": {"*": 0.03}, "I": {"*": 0.03}, "R": {"*": 0.97}}
    assert s.uncertainty_draws == 0
    rc, out, err = run(capsys, "validate", "us-federal", str(comp), str(scen))
    assert rc == 0 and "scenario ok" in out and "warning" not in err


def test_uncertain_widens_numbers(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    t = uncertain(load_prior_template("party-line"))
    assert t.roles["pro"]["*"] == PriorRange(low=0.87, high=1.0)
    assert t.roles["con"]["*"] == PriorRange(low=0.0, high=0.13)
    # Ranges stay as they are.
    assert uncertain(load_prior_template("unknown")) == load_prior_template("unknown")
    rc, out, _ = run(
        capsys, "init", "scenario", "--priors", "contested", "--pro", "D", "--con", "R",
        "--other", "I", "--uncertain",
    )  # fmt: skip
    s = Scenario.model_validate(YAML(typ="safe", pure=True).load(out))
    assert rc == 0 and s.uncertainty_draws == 200
    assert s.party_priors["R"] == {
        "*": PriorRange(low=0.2, high=0.4),
        "H1": PriorRange(low=0.3, high=0.5),
    }


def test_template_from_a_file(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    f = tmp_path / "mine.yaml"
    f.write_text(
        "schema_version: 1\nname: mine\nsummary: test\n"
        'roles: {pro: {"*": {beta: [8, 2]}}, con: {"*": 0.2}, other: {"*": 0.5}}\n'
    )
    rc, out, _ = run(capsys, "init", "scenario", "--priors", str(f), "--pro", "D", "--con", "R")
    assert rc == 0 and '  D: {"*": {beta: [8, 2]}}\n' in out and "uncertainty_draws: 200" in out


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--priors", "contested", "--pro", "D", "--con", "D"], "two roles"),
        (["--priors", "contested", "--pro", "D"], "at least one --con party"),
        (["--priors", "nope", "--pro", "D", "--con", "R"], "unknown prior template 'nope'"),
        (["--pro", "D"], "need --priors NAME"),
        (["--uncertain"], "need --priors NAME"),
    ],
)
def test_init_priors_errors(
    capsys: pytest.CaptureFixture[str], args: list[str], message: str
) -> None:
    rc, out, err = run(capsys, "init", "scenario", *args)
    assert rc == 2 and out == "" and message in err


def test_priors_only_for_scenarios(capsys: pytest.CaptureFixture[str]) -> None:
    rc, _, err = run(capsys, "init", "portfolio", "--priors", "contested")
    assert rc == 2 and "only to init scenario" in err


def test_priors_command(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, _ = run(capsys, "priors")
    assert rc == 0 and all(re.search(rf"^{n} ", out, re.M) for n in NAMES)
    rc, out, _ = run(capsys, "priors", "contested")
    assert rc == 0 and re.search(r"^con\s+0\.30\s+0\.40\s*$", out, re.M)
    rc, out, _ = run(capsys, "priors", "party-line", "--uncertain")
    assert rc == 0 and "{low: 0.87, high: 1.00}" in out
    rc, out, _ = run(capsys, "--format", "json", "priors", "unknown")
    assert rc == 0 and json.loads(out)["roles"]["pro"]["*"] == {"low": 0.5, "high": 0.95}
    rc, out, _ = run(capsys, "--format", "json", "priors")
    assert rc == 0 and [t["name"] for t in json.loads(out)] == NAMES
    rc, _, err = run(capsys, "priors", "--uncertain")
    assert rc == 2 and "needs a template NAME" in err
