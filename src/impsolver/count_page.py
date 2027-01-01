# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""One self-contained web page for counting a whip sheet, with no install and no server.

The page holds a composition's roster and the gate rules. All counting happens in the reader's
browser, and its content security policy blocks every network request. ``count-core.js`` mirrors
:mod:`impsolver.whip`; ``tests/test_count_page.py`` runs both on the same sheets.
"""

from __future__ import annotations

import html
import json
import re
from importlib import resources
from typing import Any

from . import __version__
from .model import Composition, RuleSet


def page_data(comp: Composition, rules: RuleSet) -> dict[str, Any]:
    """What the page needs: the gates and, per chamber, the seats and members."""
    return {
        "name": comp.name,
        "as_of": comp.as_of.isoformat(),
        "gates": [
            {
                "id": s.id,
                "chamber": s.chamber,
                "label": s.label,
                "rule": s.rule.model_dump(),
                "pass_direction": s.pass_direction,
            }
            for s in rules.stages
            if s.chamber in comp.bodies
        ],
        "bodies": {
            ch: {
                "seats": b.seats,
                "vacancies": b.vacancies,
                "members": [
                    {
                        "id": m.id,
                        "name": m.name,
                        "party": m.party,
                        "bloc": m.bloc,
                        "state": m.state,
                        "district": m.district,
                    }
                    for m in sorted(b.roster, key=lambda m: (m.state, m.district or 0, m.name))
                ],
            }
            for ch, b in comp.bodies.items()
        },
    }


def script_json(data: object) -> str:
    """JSON that cannot close the script element it sits in."""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return text.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def render(comp: Composition, rules: RuleSet, source: str = "") -> str:
    """The page as one HTML document. ``source`` is the roster's citation, shown in the footer."""
    web = resources.files("impsolver") / "data" / "web"

    def read(name: str) -> str:
        return (web / name).read_text(encoding="utf-8")

    seats = ", ".join(
        f"{len(b.roster)} {ch.capitalize()} members" for ch, b in sorted(comp.bodies.items())
    )
    parts = {
        "css": read("count.css"),
        "roster": html.escape(f"Roster {comp.name}, as of {comp.as_of.isoformat()}: {seats}"),
        "version": html.escape(__version__),
        "source": html.escape(source),
        "data": script_json(page_data(comp, rules)),
        "core": read("count-core.js"),
        "js": read("count.js"),
    }
    # One pass, so text that arrives in one part is never treated as another placeholder.
    return re.sub(r"\{\{(\w+)\}\}", lambda m: parts[m.group(1)], read("count.html"))
