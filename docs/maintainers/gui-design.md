# Design note: probability templates and a GUI for building input files

Status: decisions agreed (see the end of this note). Part 1 (prior templates) is built; the
GUI is not.

## Goal

Let someone build a working set of input files (composition, scenario, portfolio) without
writing YAML by hand, and give them named starting points for the probability inputs, which are
the hardest part to fill in from a blank file.

Two pieces, built in this order:

1. **Probability templates**: named presets for `party_priors`. Usable from the CLI on their own.
2. **`impsolver gui`**: a local page that builds and saves the three files, using those presets.

## What already exists

- `impsolver init composition|scenario|portfolio` writes commented starter files that validate
  together in one folder (`templates.py`).
- Pydantic models and JSON schemas for every input file (`model.py`, `schemas/`).
- `validate`, which checks the files and the references between them.
- Self-contained HTML pages with embedded JavaScript for the plan and comparison (`report.py`).
- Probability values can already be a number, a range `{low, high}` or `{beta: [a, b]}`.

## Part 1: probability templates

### What a template is

A small YAML file that gives a probability per role and stage. Roles, not parties, so every
template works the same for any party and either side, as RESPONSIBLE_USE.md requires:

- `pro`: the bloc expected to support the case
- `con`: the bloc expected to oppose it
- `other`: everyone else

```yaml
# src/impsolver/data/prior_templates/contested.yaml
schema_version: 1
name: contested
summary: Supporters nearly united; a sizeable minority of the other side is open to it.
roles:
  pro:   {"*": 0.90}
  con:   {"*": 0.30, H1: 0.40}
  other: {"*": 0.85}
```

### Starting set

| Name | pro | con | other | Purpose |
|---|---|---|---|---|
| `party-line` | 0.97 | 0.03 | 0.90 | Almost no crossing in either direction |
| `few-crossovers` | 0.95 | 0.08 | 0.88 | A handful of members cross |
| `contested` | 0.90 | 0.30 (0.40 at H1) | 0.85 | The `init scenario` starter numbers |
| `bipartisan` | 0.95 | 0.60 | 0.85 | Majority support on both sides |
| `unknown` | 0.50 to 0.95 | 0.05 to 0.50 | 0.30 to 0.90 | Ranges, for use with `uncertainty_draws` |

All numbers are placeholders to edit, the same as today's starter files. Each template gets an
uncertain variant (`--uncertain`) that widens every value into a range.

### How it is used

```bash
impsolver priors                 # list the templates
impsolver priors contested       # show one
impsolver init scenario --priors contested --pro D --con R --other I --out scenario.yaml
```

The template is **expanded into plain numbers** in the scenario file, with a comment naming the
template. The scenario schema does not change, files stay self-contained, and results do not
change if a template is later edited.

### Not proposed

- No templates named after real officials or current events.
- No template that picks a target or says which bloc is `pro`. The user always maps the roles.

### Open question

Presets shaped by history (for example "crossing rate seen in the recorded roll calls of case X")
would be useful for teaching, and public roll calls with sources are allowed by the policy. The
fixtures store totals, not votes by party, so this needs the crossover data. Left out of the
first version.

## Part 2: `impsolver gui`

### How it runs

```bash
impsolver gui            # new set of files in the current folder
impsolver gui my-case/   # open or create a folder
```

- Starts a server on `127.0.0.1` only and opens the browser. Works offline.
- Built on **FastAPI**, served by **uvicorn**, installed as an optional extra:
  `pip install "impsolver[gui]"`. The core package and CLI gain no new dependencies; without the
  extra, `impsolver gui` prints the install command and exits.
- FastAPI is chosen because it is built on Pydantic, which impsolver already uses for every input
  model, so the same models validate requests and report field-level errors with no extra code.
- The page itself is plain HTML, CSS and JavaScript shipped inside the package, like the existing
  planning page. No JavaScript build step.
- Reads and writes only inside the chosen folder. A random token in the URL keeps other local
  pages from calling it.
- The files it saves are ordinary YAML. CLI and GUI users can swap them freely.

### Screens

One page with five steps. Each step shows validation errors next to the field they belong to.

1. **Folder**: start from the starter files, or open an existing folder.
2. **Composition**: seats and vacancies per chamber; party counts, or a member table. A member
   roster made by `impsolver roster` can be loaded.
3. **Scenario**: placeholder target and office, articles, rule set. Then the probability inputs:
   pick a template, map `pro`/`con`/`other` to the parties in the composition, and edit the
   resulting table (party by stage). Optional sections for member overrides, shifts and ranges.
4. **Portfolio**: candidate table (id, scenario file or fixed probability, House and Senate
   days, ordering), dates, and the calendar with recesses.
5. **Check and run**: validate everything, then run `evaluate`, `simulate` or `portfolio` and
   show the result. For the portfolio this opens the existing planning page.

### How it is built

- **Forms** come from the existing JSON schemas where practical, with hand-made widgets for the
  probability table and the calendar.
- **Validation** reuses the Pydantic models and `check_references`. Pydantic reports the field
  path of each error, which the page uses to mark the field.
- **Saving** uses ruamel.yaml (already a dependency) so comments in existing files survive.
- **Running** calls the same functions the CLI commands call and returns their JSON output.
  Long runs (portfolio with policy simulation) report progress.
- A thin `impsolver/gui/` package: `app.py` (FastAPI routes), `static/` (HTML, CSS, JS).
- Tests use FastAPI's test client, so they run without a browser. CI installs the `gui` extra
  in one job; the other jobs check that the core package still works without it.

### Responsible use

- The notice from RESPONSIBLE_USE.md is shown on the first screen and next to results:
  every probability is the user's input, and outputs are not forecasts.
- The GUI ships no names of real officials and never suggests a target. A test checks this, as
  the existing suite does for the CLI.

## Build order

| Step | Contents | Ships as |
|---|---|---|
| 1 | Template files, schema, `impsolver priors [NAME]`, `init scenario --priors` | One PR, CLI only (done) |
| 2 | `impsolver gui` with Folder, Scenario (probability table) and Check | One PR |
| 3 | Composition and Portfolio screens | One PR each |
| 4 | Run results inside the page, progress for long runs | One PR |

Each step is usable on its own. Step 1 does not depend on the GUI.

## Decisions

1. **Role names**: `pro` / `con` / `other`.
2. **Starting set**: the five templates in the table above, with those numbers.
3. **Dependencies**: a web framework (FastAPI with uvicorn) as the optional `impsolver[gui]`
   extra, not a standard library server.
4. **First GUI PR**: the scenario screen only (Folder, Scenario, Check). The composition and
   portfolio screens follow in later PRs.

## Out of scope

- A hosted or in-browser version with no install.
- A drag-and-drop timeline editor for the plan.
- Editing rule sets or alignment files in the GUI.
