# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- A calendar page: one web page, published with the docs, that fits up to 8 cases into the 2027
  House and Senate calendars in the browser and finds the order that finishes the most.
  `impsolver calendar-page` builds it. The calendars are in `us-2027.yaml`, with their sources.
- `compositions/us-120.yaml`: the members-elect of the 120th Congress, built from
  `data/results-120.csv`. It is provisional: see DATA.md. The count page now uses it.
- A count page: one web page, published with the docs, that counts a whip sheet in the browser
  with nothing to install. It blocks its own network access, saves back to a spreadsheet and
  prints to one page. `impsolver whip page` builds one from any composition.
- Whip sheets: `impsolver whip new` writes a CSV with every member of a chamber, `whip count`
  reads the positions (yes, lean yes, undecided, lean no, no, present, absent, seat vacant) and shows the
  shortfall at a gate, and `whip apply` puts them into a scenario. Sheets without member ids are
  matched by seat and surname.
- `absent` in a scenario: member ids absent from every vote, on top of the roster's absences.
- `present_votes` in a scenario: members who answer "present" at the gates you name. They count
  toward the quorum and two-thirds of those present but on neither side, in `evaluate`, `flips`,
  `simulate`, portfolios and the planning page. Results are unchanged when it is not used.
- Prior templates: named starting probabilities for a scenario's `party_priors`, given per role
  (`pro`, `con`, `other`) rather than per party. Five are built in: `party-line`,
  `few-crossovers`, `contested`, `bipartisan` and `unknown`. `impsolver priors` lists them and
  `impsolver priors NAME` shows one.
- `impsolver init scenario --priors NAME --pro P --con P [--other P]` writes the template's
  numbers into the scenario for the parties you map to each role; `--uncertain` widens each
  number into a range and sets `uncertainty_draws`. Schema: `schemas/prior-template.schema.json`.
- `impsolver --version` prints the installed version.

### Changed
- `impsolver backtest` sizes the article column to the longest label, and widens the case and
  tally columns for long values, so the columns line up when a label such as `judgment` or a
  long case name appears.
- Backtest notes say "did not reach S2" for an article with no S2 vote, and keep "ended at S2"
  for an S2 vote that failed. The case line does the same when no article had an S2 vote.

## [0.5.0] - 2026-11-29

The Senate plan is chosen by simulation: the top plans are scored as policies, with an optional
on-time target, and the planning page shows the shared floor, reserved floor time and the spread
of each trial's end date.

### Added
- The recommended plan is chosen by simulation when the policy simulation runs: the top plans
  and each neighbour swap of the best are scored as policies on common random numbers, and the
  best by expected removals as a policy is recommended (`policy_plans` in the JSON). Portfolios
  without policy inputs give the same results.
- `on_time_target`: set aside plans in which a tried case's trial is held in time, once
  impeached, less often than this; per-case `p_on_time` in the policy result. A plan that
  leaves out a case another plan tries does not meet it (`left_out` in `policy_plans`).
- A what-if row that switches between full-day trials and half-day trials two at a time.
- Planning page, Floor time: a Senate floor row per trial that can sit at once on a shared
  floor, bands for reserved floor time, a line at `congress_end`, and whiskers from the 10th to
  the 90th percentile of each trial's end date when the plan was simulated as a policy.

## [0.4.0] - 2026-11-29

A richer Senate: shared floor time, pretrial procedure and the end of the Congress in the
schedule, a policy simulation with uncertain trial lengths and momentum, and an exact CP-SAT
solver that proves two-year windows.

### Added
- Portfolio Senate floor settings: a `senate` block (`floor_capacity`, `trial_share`,
  `max_concurrent_trials`, `committee_capacity`, `congress_end`, `reserved` floor time) and
  candidate `senate_days_range`, `transmittal_days` and `pretrial_days`. They are validated and
  scheduled: transmittal and pretrial delay the trial, no trial sits past `congress_end`, and
  a shared floor lets half-day or parallel trials run, pauses trials for reserved business and
  caps Rule XI committees. Slack and `NO_FIT` numbers count to the end of the Congress, and
  report slots gain `sat_days` and a `floor_reserved` start reason. Portfolios without these
  settings give the same results; `--solver mip` falls back to the beam when they are set.
- Policy simulation of the recommended order (`policy` in the JSON): trial lengths drawn from
  `senate_days_range`, Senate time released when a House vote fails, and `momentum` that shifts
  later trials per earlier conviction or acquittal and per month toward a date. Fixed-`p` cases
  may give `p_house`. It runs only when the recommended order uses one of these
  (`policy_draws`, default 2,000), so other results do not change; with `policy_draws: 0` or
  when it is skipped, `validate` and `portfolio` print a note.
- `impsolver portfolio --solver cp`: the exact portfolio program solved with OR-Tools CP-SAT
  (`pip install impsolver[cp]`), using interval variables so long windows can be proved (16
  random candidates over two years in about 30 s on 8 cores, where the MIP times out). It falls
  back to the beam with a note exactly as `--solver mip` does (ties keep the beam's plan, so
  the order is reproducible), and without OR-Tools it stops at once with the install command;
  the default solver is unchanged.
- A security-scan workflow: Trivy scans the repository (locked dependencies, secrets,
  misconfiguration) and Grype scans an SBOM of the installed wheel, on pull requests, on `main`
  and weekly. Findings go to the Security tab; a high or critical vulnerability with a fix fails
  the check.

## [0.3.0] - 2026-11-29

House seat changes in portfolios, per-chamber flip caps, the presiding officer on the planning
page, and a worked example for `--allow-absence`.

### Added
- The planning page's Votes tab names who presides at the Senate trial (S2): the Chief Justice
  for a presidential target, otherwise the Vice President or the president pro tempore. The
  report contract's `GateDetail` gains `presiding_officer` (#3).
- `flips --constraint` takes per-chamber caps, `house:R<=5` and `senate:R<=5`. A plain `R<=5`
  still caps both chambers together, and both forms can be combined (#5).
- Portfolio `roster_changes` accept House seat changes. A case's House gates use the House
  roster in force on its House vote (the last day of its House phase), and its Senate gates the
  Senate roster in force when its trial starts, so P₀ is simulated per pair of epochs. Slots gain
  `house_epoch`, decision-tree nodes `tried_house_epoch`, and with House changes `p0_epochs`
  holds one value per pair of epochs, flattened. Portfolios without House changes are unchanged
  (#15).
- A worked example, *Attendance sensitivity*, for `flips --allow-absence`, contributed by
  kalidatuna (#7).

### Changed
- `flips.parse_constraints` returns caps keyed by `(chamber, bloc)`, with chamber `None` for a
  combined cap, instead of by bloc.

## [0.2.0] - 2026-11-28

A planning page for portfolios, an exact portfolio solver, more historical validation, and
inputs from new rosters and outside scores.

### Added
- The `compare-plans --html` page reuses the planning page's drawings: each portfolio side shows
  its recommended order on the lane calendar, and each scenario side shows every gate's counted
  tally against its threshold with the rule in words. Scenario sides carry the gate detail as
  `gates`, and portfolio sides carry annotated slots. No result changes.
- What-if controls on the planning page. Each gate panel in the Votes tab has a form that redoes
  the gate's counted arithmetic in the browser: more members absent from a bloc, uncertain members
  of a bloc counted as PRO, and other cutoffs (locked when a scenario supplies prior ranges). It
  shows new values beside the unchanged ones and says the simulation is not re-run. The Floor time
  tab gains an Other settings section: the recommended order re-scheduled with one more or one
  fewer House lane, with trial Saturdays switched, with durations scaled, and with each pair of
  neighbours swapped, each with its own lane calendar. Reports carry these as `what_if` rows, and
  `ScenarioMeta.uncertain_priors` says whether a scenario has prior ranges. No result changes.
- The planning page shows uncertainty more plainly. Each gate gets a histogram of the simulated
  PRO count over the draws that reach it, on the tally strip's scale, with the share on each side
  of the line as a frequency. Percentages are rounded to a whole percent when their standard error
  is over half a point. Numbers are tagged supplied, counted or simulated. The summary states the
  removals distribution in words, and a footer lists the version, draws, files and seeds. The
  member list adds a simulated decisive share (the share of draws in which the gate's result
  would flip if that member's vote flipped). `simulate_article(..., detail=True)` and
  `run_raw(..., decisive=True)` supply the new per-gate fields; they read the same draws, and no
  result changes.
- The Floor time tab of the `portfolio --html` page draws each plan by resource: a lane calendar
  with a row per House lane, a row for cases waiting for the Senate floor, the Senate committee
  and the single Senate floor, with idle gaps, per-chamber recess bands and a whole-window view
  to the deadline. It adds a session-day budget, the rule behind each case's dates, and the
  numbers behind each left-out case. It replaces the one-row-per-case timeline. No result changes.
- The `portfolio --html` page has four tabs (Votes, Floor time, Outcomes, What moves it) that work
  with the keyboard, keep the selected tab, case and gate in the URL fragment, and print as
  stacked sections. The new Votes tab replaces the gate chips and the pivot tables: per case a
  gate ladder (share of draws that reach each gate, and the pass rate once reached), and per gate
  a tally strip against the threshold, the rule in words, a table by bloc, every member by
  supplied probability with the rank pivot, a folded member list, and the votes needed as members
  go absent. No result changes.
- The portfolio JSON report is now complete enough to draw the planning page from it alone
  (`schema_version: 2`, schema in `schemas/report.schema.json`). New fields, all additive: `meta`
  and `inputs`; on each slot its House lane, the rule that set each date, committee dates, waiting
  and slack in session days; a session-day `budget` per plan; `numbers` behind each dropped
  candidate's reason; the re-scheduled `slots` on each sensitivity row; and `gates`, with each
  gate's rule in words, tally by bloc and every member's supplied probability and classification.
  No result changes.
- `impsolver roster --from-results RESULTS.csv --source TEXT` builds a composition for a new
  Congress from certified results: returning members matched by Bioguide ID (or flagged,
  strictly one-to-one surname + given-name + state matches against `--previous`, keeping a
  previous caucus when the party is unchanged), `new:ST-DD`/`new:ST-S1` placeholders,
  vacancies, optional Senate holdovers; no real 120th roster is shipped.
- `impsolver roster --member-scores FILE.csv` (user-supplied `id,score,source`, standardized per
  source) and scenario `score_prior: {BLOC: {slope, intercept}}`, a logit shift for scored members
  without congressional history in any chamber of the alignment file (chambers it does not cover
  are skipped with a warning; a source with commas must be quoted); no scores are shipped and
  default results are unchanged.
- A JOSS-style methodology paper draft (`paper/paper.md`, `paper/paper.bib`) quoting only numbers
  the code produces, with the commands in an appendix and a test that keeps them current.
- Backtest fixtures for Belknap (1876) and the Senate trials of Judges Swayne, Archbald, Ritter,
  Claiborne, Hastings, Nixon and Porteous, with their disqualification votes.
- Optional random attendance in the Monte Carlo (`attendance: random`, `absence_rate`, member
  `p_absent`, and `n_missed`/`n_possible` in alignment files); the default `fixed` leaves results unchanged.
- Scenario option `gate_correlation` (0 to 1, default 1) sets how much each member's Monte Carlo
  draw carries from one gate to the next in a chamber; marginals are preserved and default
  results do not change.
- `evaluate` lists, per article, the members nearest the threshold at the binding gate (by the
  supplied probabilities), in its text and JSON output and on the `portfolio --html` page.
- `impsolver validate --portfolio FILE` checks a portfolio and every scenario it references, and
  `impsolver init scenario|portfolio|composition` writes commented templates that validate (#4).
- `impsolver score` scores per-member crossing predictions on the crossover fixtures (Brier and log
  loss) over a grid of β, ρ, alignment weight and κ, with leave-one-event-out scores when there is
  more than one event; it reports only, and no default changes.
- Crossover fixtures take an optional `not_voting` list, and `impsolver score` leaves those members
  out instead of scoring them as non-crossers (2021: 41 House and 8 Senate Republicans of the 116th).
- `impsolver align` pools several congresses, optionally with a recency weight (`--half-life`, in
  congresses; recorded as `half_life`), and `alignment/us-116-118.json` pools the 116th to 118th
  Congresses (Voteview checksums added); `us-116.json`, `us-119.json` and default results are unchanged.
- `party_priors` and `overrides` values may be a range `{low, high}` or `{beta: [a, b]}`;
  `uncertainty_draws` (or `simulate --uncertainty-draws`) reports P(removal) with a 5-95% interval
  over them, and `evaluate` widens its bounds to the range; number-valued results are unchanged.
- Portfolio `roster_changes` (dated vacancies and new seats): P0 is computed per roster epoch and
  each trial uses the roster in force on its first day; without changes results do not change.
- The `portfolio --html` page has a tornado chart per scenario case (P with each bloc prior ±0.05,
  rho ±0.2 and fatigue ±0.2, common random numbers; also `tornado` in the JSON), and
  `impsolver compare-plans A.yaml B.yaml [--html OUT]` shows two portfolios or two scenarios side
  by side; default results do not change.
- `impsolver portfolio --solver mip [--time-limit SECONDS]` proves the best plan with a PuLP/CBC
  MIP, falling back to the beam with a note when it cannot (time limit, succession, roster
  changes, or a bound only reachable by running House work out of trial order); the default
  solver is unchanged.

### Removed
- `report.gate_paths` and `report.pivots_html`, which the Votes tab replaced.

### Changed
- Lane calendars label weeks when the displayed window spans fewer than 60 days.
- `portfolio` with succession rules: after each trigger's verdict, every branch re-orders the cases
  not yet started (all orders when at most 6 remain); a case already started stays in the plan
  with its House start. The decision tree shows each branch's order. Expected removals with
  succession can rise and the recommended order can change; portfolios without succession rules
  are unchanged.
- `backtest` scores completion per case (a conviction on any article completes it) instead of per
  article, adds a case-level line to `path_checks`, and fails a fixture with no required-stage vote.
- The ILP runs on PuLP 4 (`pulp[cbc]>=2.9,<5`; CBC now comes from the `cbcbox` wheel). Flip and
  absence counts are unchanged; among near-tied solutions, the members or gates listed can differ
  by CBC build (#9).
- `portfolio`: a candidate without `article` now counts removal on any article, P0 = P(at least one
  article completes) from one simulation with shared draws across articles, also in the joint
  removals distribution; default numbers change only for scenarios with more than one article.

### Fixed
- `roster --from-results` and `--member-scores` reject a name with an unquoted comma, cite
  physical file lines, keep the newest of several `--previous` rosters and keep given-name
  initials such as "SMITH, V.". `score_prior` now widens low and high bounds without a
  `defection_prior`, and a `score_prior` bloc with no `party_priors` entry is a warning.
- Accessibility of the HTML pages, checked with axe-core (WCAG 2 A and AA plus best practices) on
  every tab, in light and dark, and with scripts off: the plan picker is a labelled group of
  toggle buttons instead of buttons with a tab state and no tab role, regions that scroll
  sideways take keyboard focus, and the sensitivity table's last column has a heading.
- The planning page's pivot list uses the same article as its gate-path
  row; `gate_correlation` keeps the bloc swing fixed across gates so national and portfolio-shared
  swings stay shared; a multi-article candidate is simulated once per article; `attendance: random`
  with no absence rates warns; `evaluate` and `flips` note that they use fixed attendance; CBC runs
  with a zero gap on every PuLP version.
- `compare-plans` and the tornado charts use the P0 of the roster in
  force at each trial; `evaluate` widens its bounds for range and Beta priors when a defection
  prior is set; warnings from later rosters are reported; `compare-plans` scenario rows use point
  priors throughout; `score` lists alignment weights per chamber. `roster_changes` now accepts
  Senate changes only, because a case's roster is chosen by its trial start, after its House vote
  (#15).

## [0.1.0] - 2026-11-27

First public release.

### Added
- Gate math for U.S. federal impeachment and removal (H1, H2, S1, S2, S3), paths A and B, quorum.
- `evaluate`, `flips` (exact ILP by default, greedy optional), `simulate` (Gaussian copula with
  optional co-defection loadings), `viability`, `compare`, `backtest`, `calibrate`, `validate`,
  `schema`.
- `portfolio` scheduling with House concurrency, one Senate trial at a time, calendars,
  deadlines, fatigue, causal succession branches, sensitivity and the joint removals
  distribution; `--html` writes a self-contained planning page.
- `roster` and `align` importers for Voteview data, with per-member caucus mappings and
  `--vacate` for resignations Voteview does not show yet.
- Historical fixtures for Johnson (1868), Clinton (1998), Trump (2019 and 2021) and Mayorkas
  (2024), each checked against House Clerk and Senate records.
- `DATA.md` and `CITATION.cff`; generated rosters and alignment files carry the Voteview
  citation and access date (`--accessed`).
- Docs site with methodology, worked examples (generated and checked in CI), CLI and API
  reference, and a demo planning page.
- Community and project files: RESPONSIBLE_USE, CODE_OF_CONDUCT, SECURITY, GOVERNANCE,
  issue forms, PR template, CODEOWNERS; REUSE-compliant licensing.
- CI on Linux, macOS and Windows; CodeQL; OpenSSF Scorecard; Dependabot; release workflow with
  PyPI trusted publishing and build attestations; `uv.lock`; checksummed data and
  `make reproduce`.
- Scenario options `senate_tie_break`, `national_swing` and `alignment_chamber_weight` (the
  Senate defaults to 0).
