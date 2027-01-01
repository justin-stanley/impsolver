# Getting started

## Install

impsolver needs Python 3.12 or newer. The ILP solver (CBC) comes with it through PuLP's `cbc`
extra, so nothing else is required, and everything runs offline.

!!! note "Where CBC comes from"
    PuLP 4 no longer bundles CBC. impsolver depends on `pulp[cbc]`, which installs the
    [cbcbox](https://pypi.org/project/cbcbox/) wheel (macOS 15+, Linux x86_64 and aarch64,
    Windows x64). Where cbcbox has no wheel, the installer falls back to an older PuLP (2.9 or
    3.x), which bundles CBC for the common platforms; impsolver works with it too. If no CBC is
    found, `impsolver flips` stops with an error saying so: put a `cbc` executable on `PATH`, or
    use `--greedy`.

```bash
pip install "git+https://github.com/justin-stanley/impsolver@v0.5.0"
impsolver --help
```

impsolver is not on PyPI yet.

To work on the code instead:

```bash
git clone https://github.com/justin-stanley/impsolver
cd impsolver
uv sync --extra dev        # or: pip install -e '.[dev]'
```

## Your first run

The repository's `examples/` folder holds placeholder scenarios. Start with the backtest, which
replays real roll calls against the built-in rules:

--8<-- "examples/generated/backtest.md"

## The three input files

1. **Rules** describe the gates. Use the built-in set with `rules: us-federal`, or point to your
   own YAML file.
2. **A composition** lists who holds each seat. Write one by hand, use party shorthand
   (`party_shorthand: {R: 219, D: 214}`), or build one from Voteview with `impsolver roster`.
   For a new Congress that has not voted yet, `impsolver roster --from-results RESULTS.csv`
   builds one from certified election results (see
   [Data](data.md#a-roster-for-a-new-congress-from-certified-results)).
3. **A scenario** names the target and gives probabilities: party priors per bloc and stage,
   per-member overrides, and optional shifts.

```yaml
schema_version: 1
target: {name: Example Official, office: cabinet_secretary}
rules: us-federal
composition: ../compositions/shorthand-119.yaml
party_priors:
  D: {"*": 0.95}
  I: {"*": 0.9}
  R: {"*": 0.08, H1: 0.15}
```

Check files with `impsolver validate us-federal COMPOSITION SCENARIO`. It fails on unknown stage
keys and warns about member ids or blocs that the composition does not contain.

## Count a whip sheet in your browser

The [count page](count/index.html) needs no install. Open or paste a spreadsheet of where members
stand, or set positions on the page, and it shows the votes needed, the shortfall and who is still
undecided. It prints to one page and saves back to a spreadsheet. Everything happens in your
browser: the page's security policy blocks every network request. You can also save the page and
open it with no connection. `impsolver whip page COMPOSITION --out count.html` builds one for
another roster.

## Fit several cases into the calendar in your browser

The [calendar page](calendar/index.html) takes up to 8 cases, each with the House and Senate days
it needs, and lays them on the published 2027 calendars. It shows which cases reach a verdict in
time and the order that finishes the most of them. It is calendar arithmetic only: the lengths are
yours, and it says nothing about whether a vote would pass. The Senate tries one case at a time.
For odds, shared floor time, succession or fatigue, use
[a portfolio](examples/portfolio.md). `impsolver calendar-page FILE` builds the page from another
calendar.

## Count a whip sheet from the command line

If you already track where members stand, you need no probabilities. Write a blank sheet, fill in
the `position` column in any spreadsheet program, save it as CSV and count it:

```bash
impsolver whip new compositions/us-120.yaml --chamber senate --out senate.csv
impsolver whip count senate.csv --composition compositions/us-120.yaml --gate S2
```

Positions are `yes`, `lean yes`, `undecided`, `lean no`, `no`, `present`, `absent`, `seat vacant` or blank. They
are about the case, not the motion: `yes` means the member votes to move the case forward, which
is a nay on a motion to table or dismiss. Your own sheet works too if it has a `position` (or
`status`, or `vote`) column and either member ids or names and states.

To simulate from the sheet, `impsolver whip apply senate.csv --scenario scenario.yaml --chamber
senate --out scenario-whip.yaml` writes the positions into a scenario. It uses 0.98 for yes, 0.8
for lean yes, 0.5 for undecided, 0.2 for lean no and 0.02 for no. Those are placeholders to edit.

## Start from templates

`impsolver init` writes a commented starter file that validates as it is. Every template uses
placeholder officials and placeholder numbers; replace them with your own. The three templates
refer to each other by name, so write them into one folder:

```bash
mkdir my-case && cd my-case
impsolver init composition --out composition.yaml
impsolver init scenario --out scenario.yaml        # names composition.yaml
impsolver init portfolio --out portfolio.yaml      # names scenario.yaml
```

Without `--out`, `init` prints the template to standard output. It never overwrites an existing
file unless you pass `--force`. The composition template uses placeholder party counts, not a
real Congress: take current figures from the House Clerk and senate.gov, or build a roster with
`impsolver roster`.

### Probabilities from a prior template

The hardest part of a scenario to fill in is `party_priors`: the probability that each party's
members vote for the case at each stage. A prior template is a named starting point. It gives
probabilities for three roles: `pro` (the side expected to support the case), `con` (the side
expected to oppose it) and `other`. You say which party plays which role, so every template works
the same way for any party.

--8<-- "examples/generated/priors.md"

`impsolver priors NAME` shows one template's numbers. Use one when you write the scenario:

```bash
impsolver init scenario --priors contested --pro D --con R --other I --out scenario.yaml
```

The template's numbers are written into the scenario as plain `party_priors`, with a comment
naming the template, so the file stands on its own and you edit it like any other. Give several
parties as `--pro D,I` or by repeating the option. Every party in the composition needs a role,
or `simulate` stops with "no probability for member". `--uncertain` widens each single number p
into the range p - 0.1 to p + 0.1 and sets `uncertainty_draws`, so `simulate` reports an
interval over the priors; the `unknown` template is written as ranges already. `--priors` also
accepts a path to your own template file; the format is in the
[file-format reference](reference/file-formats.md#prior-templates).

Every template's numbers are placeholders, not estimates for any real case.

## Validate a portfolio

```bash
impsolver validate us-federal composition.yaml scenario.yaml
impsolver validate --portfolio portfolio.yaml
```

`validate --portfolio` loads the portfolio and every scenario its candidates reference, without
simulating them. It fails (exit status 2) on schema errors, on an `after`, `excludes`,
`variant_of` or `succession` id that names no candidate, on a missing scenario file, on an
`article` the scenario does not list, and on any warning. Warnings print as
`warning: candidate ID: ...`, the same way `impsolver portfolio` prints them.

## Next steps

- [Rules and gates](methodology/gates.md) explains what each gate needs.
- [One hypothetical case](examples/single-case.md) walks through `evaluate`, `flips` and
  `simulate`.
- [Several cases at once](examples/portfolio.md) covers the scheduler and the planning page.
