# File formats

All inputs are YAML (or JSON) validated against strict schemas: unknown keys are errors. The
schemas are generated from the models with `impsolver schema --out schemas`. A test fails when
the committed copies fall out of date.

`impsolver init composition|scenario|portfolio` writes a commented starter for each of the files
you edit by hand, and `impsolver validate` checks them (`--portfolio FILE` for a portfolio and
the scenarios it references). See [Getting started](../getting-started.md#start-from-templates).

| File | Schema | Example |
| --- | --- | --- |
| Rule set | `schemas/rules.schema.json` | `src/impsolver/data/rules/us-federal.yaml` |
| Composition | `schemas/composition.schema.json` | `compositions/shorthand-119.yaml`, `compositions/us-119.yaml` |
| Scenario | `schemas/scenario.schema.json` | `examples/scenario-example.yaml` |
| Portfolio | `schemas/portfolio.schema.json` | `examples/portfolio-example.yaml` |
| Session calendar | `schemas/calendar.schema.json` | `src/impsolver/data/calendars/us-2027.yaml` |
| Alignment | `schemas/alignment.schema.json` | `alignment/us-116.json`, `alignment/us-116-118.json` (pooled) |
| Historical fixture | `schemas/fixture.schema.json` | `src/impsolver/data/fixtures/trump-2021.yaml` |
| Crossover fixture | `schemas/crossovers.schema.json` | `src/impsolver/data/fixtures/members/trump-2021-crossovers.yaml` |

A composition member may carry `score` (a standardized external score) and `score_source` (its
citation). `impsolver roster --member-scores FILE.csv` writes both from a CSV with the columns
`id,score,source` that you supply; scores are standardized within each source. Quote a `source`
that contains commas (a citation usually does): a row with more or fewer than three fields is
rejected rather than cut. impsolver ships no
such file; see [data sources](../data.md#member-scores-user-supplied). A scenario's `score_prior`
(`{BLOC: {slope, intercept}}`, intercept default 0) uses them; see the
[model](../methodology/model.md#score-prior).

Paths inside a scenario or portfolio are relative to that file. A scenario's `rules` may instead
name a built-in rule set (`us-federal`).

## Prior values in a scenario

Each value in `party_priors` and `overrides` is one of:

| Form | Example | Meaning |
| --- | --- | --- |
| number | `0.3` | P(PRO), between 0 and 1 |
| range | `{low: 0.2, high: 0.4}` | somewhere in [low, high]; needs 0 <= low <= high <= 1 |
| Beta | `{beta: [3, 7]}` | Beta(a, b) with a, b > 0; mean a / (a + b) |

`uncertainty_draws` (integer, default 0) sets how many outer draws `simulate` takes over the
ranges and Beta priors. How each command uses these forms is in
[uncertain priors](../methodology/model.md#uncertain-priors). Member `p_pro` values in a
composition are always numbers.

## Members answering "present"

`present_votes` maps member ids to the stages where they answer "present" rather than vote; `"*"`
means every stage:

```yaml
present_votes:
  A000001: [H1]
  B000002: ["*"]
```

They count toward the quorum and two-thirds of those present, but on neither side
([the gates](../methodology/gates.md)). An unknown stage is an error; an unknown member is a warning.

## Prior templates

A prior template (`schemas/prior-template.schema.json`) is a starting point for a scenario's
`party_priors`. `impsolver init scenario --priors` accepts a built-in name or a path to one:

```yaml
schema_version: 1
name: my-template
summary: One line shown by `impsolver priors`.
roles:
  pro:   {"*": 0.90}            # the side expected to support the case
  con:   {"*": 0.30, H1: 0.40}  # the side expected to oppose it
  other: {"*": 0.85}            # everyone else
```

`roles` needs all three of `pro`, `con` and `other`. Each table has the same form as a
`party_priors` entry: stage keys or `"*"`, and values that are numbers, ranges or Beta priors.
Templates name roles, never parties or officials.
