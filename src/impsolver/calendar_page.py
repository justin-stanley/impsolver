# SPDX-FileCopyrightText: 2026 Justin Stanley
# SPDX-License-Identifier: MIT
"""One self-contained web page that fits several cases into the published session calendar.

It works like the count page: everything runs in the reader's browser and the page blocks its own
network access. ``calendar-core.js`` mirrors the simple model of :mod:`impsolver.portfolio`
(``place`` without a shared floor); ``tests/test_calendar_page.py`` runs both on the same cases.
"""

from __future__ import annotations

import html
import re
from importlib import resources
from pathlib import Path
from typing import Any

from . import __version__
from .count_page import script_json
from .loader import load_model
from .model import CongressCalendar

COMMITTEE_FLOOR_DAYS = 2  # as PortfolioCandidate.committee_floor_days
BUILTIN_CALENDARS = Path(str(resources.files("impsolver") / "data" / "calendars"))


def load_calendar(ref: str) -> CongressCalendar:
    """A calendar by file path or built-in name (``us-2027``)."""
    path = Path(ref)
    if not path.is_file():
        built_in = BUILTIN_CALENDARS / f"{ref}.yaml"
        if built_in.is_file():
            path = built_in
    return load_model(CongressCalendar, path)


def page_data(cal: CongressCalendar) -> dict[str, Any]:
    data = cal.calendar.model_dump(mode="json")
    return {
        "name": cal.name,
        "start": cal.start.isoformat(),
        "end": cal.end.isoformat(),
        "committee_floor_days": COMMITTEE_FLOOR_DAYS,
        **data,
    }


def render(cal: CongressCalendar) -> str:
    """The page as one HTML document."""
    web = resources.files("impsolver") / "data" / "web"

    def read(name: str) -> str:
        return (web / name).read_text(encoding="utf-8")

    parts = {
        "css": read("count.css"),
        "calcss": read("calendar.css"),
        "calendar": html.escape(cal.title),
        "version": html.escape(__version__),
        "floordays": str(COMMITTEE_FLOOR_DAYS),
        "source": html.escape(" ".join(cal.sources)),
        "data": script_json(page_data(cal)),
        "core": read("count-core.js"),
        "calcore": read("calendar-core.js"),
        "js": read("calendar.js"),
    }
    # One pass, so text that arrives in one part is never treated as another placeholder.
    return re.sub(r"\{\{(\w+)\}\}", lambda m: parts[m.group(1)], read("calendar.html"))
