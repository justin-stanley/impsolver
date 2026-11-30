# Portfolio scheduling

`impsolver portfolio` orders and schedules several user-supplied cases to maximise expected
removals: E = Σ wᵢ · Pᵢ over the cases that finish by their deadlines.

## Time model

- The House works on up to `house_concurrency` cases at once. The Senate holds one trial at a
  time.
- Durations are working days on each chamber's calendar, which has weekdays and recess ranges.
  Trials may also sit on Saturdays (`trial_saturdays`).
- Each phase starts the working day after the previous one ends. Senate time is reserved even if
  the House vote might fail. This is conservative.
- `senate_committee: true` sends evidence to a Senate committee first, then holds a short floor
  phase (`committee_floor_days`).

## Senate floor settings

A portfolio may describe how the Senate floor is shared and the procedure between the House
vote and the trial. With none of these set, scheduling is exactly as described above.

```yaml
senate:
  floor_capacity: 1.0        # share of a sitting day available; default 1.0
  trial_share: 1.0           # share a trial takes; 0.5 = afternoon-only trials
  max_concurrent_trials: 1   # more than one only if trials can share days
  committee_capacity: 2      # Rule XI committees at once; unset = unlimited
  congress_end: 2029-01-03   # no trial may run past this day
  reserved:                  # competing business that takes floor share
    - {start: 2027-09-08, end: 2027-09-30, share: 0.5, label: appropriations}
candidates:
  - id: CASE-A
    senate_days: 12
    senate_days_range: {low: 8, mode: 12, high: 30}  # must contain senate_days
    transmittal_days: 0      # days the House holds the articles after its vote
    pretrial_days: 3         # summons, answer and organizing resolution
```

`trial_share` may not exceed `floor_capacity`, nor may `max_concurrent_trials` trials of
`trial_share` together. Shares are scheduled in thousandths of a day, so both must be at least
0.001. A reserved window may take the whole floor (trials pause there) but must
overlap the planning window. `senate_days_range` is for floor trials, so a `senate_committee`
case may not give one.

How they are scheduled:

- **Procedure.** The Senate can take a case up `transmittal_days` calendar days after the House
  vote, plus `pretrial_days` Senate working days. This applies with or without a shared floor.
  Pretrial days scale with the duration sensitivity like trial days; transmittal is the House's
  choice of date and does not.
- **End of the Congress.** No trial may sit on or after `congress_end`, even with
  `trial_carryover`.
- **Shared floor.** The floor is shared when `trial_share` is below 1.0 (including a reduced
  `floor_capacity`),
  `max_concurrent_trials` is above 1, any `reserved` window is set, or `committee_capacity` is
  set. Then `senate_days` counts full-day equivalents: a trial sits on each trial day where
  reserved business, the trials already sitting and its own `trial_share` fit within
  `floor_capacity` and fewer than `max_concurrent_trials` are sitting, and skips the other days.
  It needs `ceil(senate_days / trial_share)` sitting days, so a half-day trial takes twice as many
  days but leaves the other half for legislation or a second trial. A reserved window with share
  1.0 pauses every trial until it ends. The report counts a shared trial's `trial_days` as the
  days it sat, its floor use in full-day equivalents, and a wait for reserved business as
  `floor_reserved`.
- Trials still start in plan order (a later case's trial never starts before an earlier one's),
  so the attempt number that fatigue counts is unchanged. They may overlap where there is room.
- **Committees.** With `committee_capacity`, a Rule XI committee needs that many free committee
  slots for its whole run of `senate_days` Senate working days and waits for one otherwise.
- The search's pruning compares the floor and committee use day by day, so the exact search stays
  exact. `--solver mip` and `--solver cp` do not model these settings and fall back to the beam
  with a note.
- `senate_days_range` does not change the plan's calendar, which uses `senate_days`; the policy
  simulation below draws from it.

## Policy simulation

The plan books a fixed calendar: each trial takes `senate_days` and the Senate time of a case is
held even if its House vote fails. When a portfolio has a `senate_days_range`, a `p_house` or
`momentum`, `portfolio` also simulates the recommended order as a policy over `policy_draws`
draws (default 2,000; 0 turns it off, and `validate` and `portfolio` then print a note). Only the
cases in the recommended order count. Each draw walks the order through time:

- each trial's length is drawn from its `senate_days_range` (triangular: low, mode, high);
- a case whose House vote fails holds no trial, and later trials move up;
- a trial that no longer fits its deadline or `congress_end` is not held ("too late");
- each held trial's chance moves on the logit scale by fatigue (−`fatigue_delta` per trial
  already held in that draw) and by `momentum`. As in the plan, the shift applies to the overall
  chance of removal; the House chance stays put, so the chance of conviction once impeached is
  the shifted overall chance divided by the House chance (at most 1);
- a case that holds no trial excludes nothing, and a case `after` it waits only for its House
  vote.

```yaml
momentum:
  conviction: 0.3    # added per earlier conviction in the same draw
  acquittal: -0.3    # added per earlier acquittal in the same draw
  per_month: 0.05    # added per month from start to the trial's first day
  until: 2028-11-07  # stop the monthly build-up here
candidates:
  - {id: CASE-B, p: 0.4, p_house: 0.8, house_days: 10, senate_days: 8}
```

`p_house` is for fixed-`p` cases: the chance the House impeaches, so `p` (removal) may not exceed
it. Without it the House always passes a fixed-`p` case. A scenario case's House result comes
from its own simulation.

Outcomes keep the joint simulation's correlation (one shared party-swing stream), and each
scenario case's run is shifted to the plan's P0 as for the removals distribution. Each case's
draw is reduced to its House result and a uniform number placed so that, at the case's base
chance of removal once impeached, it is removed exactly when the joint simulation removed it; a
shifted chance moves that cut-off. With fixed lengths, every House vote passing and no momentum,
the simulated mean matches the plan's expected removals up to sampling noise (a test checks
this).

The result (`policy` in the JSON, "As a policy" in the text) gives expected removals and their
distribution, and per case the chances it is impeached, tried, too late and removed, with the 10th
to 90th percentile of its trial's last day and its on-time chance `p_on_time` (the chance its trial
is held in time in the draws where the House would impeach, so a House phase pushed out of the
window counts as late). Succession rules and roster changes are not simulated as
a policy yet, and `policy_note` says so.

### Choosing the plan by simulation

The search ranks plans on the fixed calendar with count-based fatigue, and it keeps only the best
ordering of each set of cases. So when the policy simulation runs, impsolver scores more than one
plan as a policy: the `top` plans and every swap of two neighbours in the best one. Every plan is
walked on the same draws (each case has its own random stream), so differences between plans come
from the order, not sampling noise. The recommended plan is the one with the best expected removals
as a policy; a tie keeps the search's choice. Momentum, time pressure, uncertain lengths and failed
House votes can therefore change the order, and the policy notes say when they did.

```yaml
on_time_target: 0.9   # every tried case must be held in time in 90% of the draws it is impeached
```

With `on_time_target`, a plan in which any case's `p_on_time` is below the target is set aside
unless no plan meets it (then the best is kept and a note says so). A plan that leaves out a case
another scored plan tries does not meet the target either (its `left_out` lists those cases), so
the target cannot be met by dropping the case at risk. `on_time_target` alone also
turns the policy simulation on. `policy_plans` in the JSON (and "Plans scored as policies" in the
text) lists each plan scored, with its fixed-calendar and policy values, its lowest on-time chance
and whether it meets the target. When the simulation picks a plan other than the fixed-calendar
best, the sensitivity and what-if rows count only regret beyond the gap already accepted at the
supplied settings, so the choice alone does not make the plan look fragile.

## Which article counts

A case backed by a scenario is removed if any of its articles convicts. When the candidate leaves
`article` unset, P₀ is the chance that at least one of the scenario's articles completes its path,
from one joint simulation: every article sees the same party swings and member draws, so articles
are as correlated as the scenario's members make them. P₀ is therefore at least the best single
article's chance and at most the sum. The gate-path panel shows the gates of the likeliest
article. Set `article` to score one article alone. A scenario with one article gives the same P₀ as
before.

## Fatigue

Each later trial can be harder: P = σ(logit P₀ − δ · m), where m is the number of earlier trials.

## Search

Plans are built one case at a time. Partial plans covering the same set of cases are pruned when
another is at least as valuable and frees the House and Senate no later. A plan is also dropped
when even an optimistic bound cannot reach the current top plans. Up to 10 eligible cases the
search is exact; above that a beam keeps the 4,096 best partial plans.

### Exact solver (`--solver mip`)

`impsolver portfolio FILE --solver mip` also solves the portfolio as a mixed-integer program
(PuLP with CBC). It is meant for portfolios above `exact_limit`, where the search is a beam and
its answer is not proved best. For every candidate the program chooses whether to try it, the day
its House phase starts and the day its trial starts. The constraints are:

- at most `house_concurrency` House phases on any day;
- one trial at a time;
- releases, deadlines, `after`, `excludes` and Senate committees, on the same working-day
  calendars as the search. A committee case with no floor days holds no Senate time, but, as in
  the search, it starts only once the floor is free.

With fatigue, each tried case gets a position (its attempt number) that follows the order of the
trial starts.

Every plan the search can build is a solution of the program, so the program's optimum is an
upper bound on any plan the search could find, even with `--exhaustive`. The program is looser
than the search in one way: it can run House work out of trial order, which a plan built one
case at a time cannot. Without releases or `after`, the search's House starts always follow the
trial order, so the program requires the same, and its optimum is exactly the search's.

The reported plan is always one the search could have built. impsolver re-schedules the
program's trial order one case at a time, keeps that or the beam's plan, whichever is better,
and reports it as proved best only when it reaches the program's optimum. A plan proved best this
way equals the exhaustive search's best value. The tests check this against `--exhaustive` on
random portfolios.

How it runs:

- The beam search runs first, and its best plan is the program's starting solution.
- Each solve has a CPU-time limit, `--time-limit SECONDS` (default 60). CPU time is used because
  CBC's wall clock can run fast when the machine sleeps.
- The plan, the six sensitivity rows and the what-if settings are solved separately, so a
  run can take up to ten times the limit.
- Only the single proved-best plan is reported, not the top `top` plans.
- `--exhaustive` cannot be combined with `--solver mip` (or `--solver cp`).

impsolver keeps the beam search's answer, prints a `note:` on stderr and lists the note in
`solver_notes` in the JSON when:

- the solver stops at its time limit before proving a result;
- no plan built one case at a time was found to reach the program's optimum. This happens when
  the optimum needs House work out of trial order, or above `exact_limit` when the beam missed
  the plan that reaches it. The beam's plan is then not proved best;
- the portfolio has succession rules, or roster changes that change a case's P, which the
  program does not model;
- the program's result is below the beam's (a safeguard that should never trigger).

`solver` in the JSON says which method produced the recommended plan.

The program uses one variable per candidate and possible start day, so its size grows with the
window, and fatigue makes it much harder to prove. In testing, 16 candidates over a three-month
window were proved in seconds; over two years (the 16-candidate test portfolio) CBC did not
finish within the limit and impsolver fell back to the beam. Use it for short windows or for
checking the beam on a hard portfolio; the default solver is unchanged.

### Exact solver for long windows (`--solver cp`)

`impsolver portfolio FILE --solver cp` solves the same program as `--solver mip` with Google
OR-Tools CP-SAT (`pip install 'impsolver[cp]'`). It uses the same start-day tables, so working
days, recesses, committees and deadlines match the search exactly, but writes each House phase
and trial as an interval: House phases share a cumulative with capacity `house_concurrency`,
trials that hold the floor may not overlap, and with fatigue each case takes one position in an
assignment of cases to positions, ordered by its trial start. It does not need one variable per
candidate and day, which is what keeps the MIP from proving long windows.

Everything said above about the MIP holds for it: its optimum bounds every plan the search can
build, the reported plan is always one the search could build, it is proved best only when it
reaches that bound, and it falls back to the beam with the same notes. `--time-limit` is wall
time here (CP-SAT runs 8 workers in parallel, so which of several equally good orders it finds
can vary between runs; a tie with the beam's plan keeps the beam's, so the reported order is
reproducible whenever the beam already found a best plan). Without OR-Tools installed,
`--solver cp` stops at once with the install command, before any search. If CP-SAT reports the
program infeasible or invalid, impsolver keeps the beam's answer and asks for a bug report. In testing, the 16-candidate random portfolio
over a whole two-year window was proved in about 30 seconds on 8 cores, and the proved plan beat
the beam's (8.202 against 8.110 expected removals). It does not yet model a shared Senate floor,
pretrial or transmittal days, or `congress_end`, and says so when they are set.

## Seat changes

A portfolio can list dated changes to who holds a seat, such as a resignation, a death, or a
successor sworn in:

```yaml
roster_changes:
  - {date: 2027-03-01, chamber: senate, vacate: SEN-B-07}       # seat falls vacant
  - date: 2027-04-15
    chamber: senate
    seat: {id: SEN-NEW-1, name: Placeholder successor, party: B}  # fills a vacancy
  - {date: 2027-05-01, chamber: senate, vacate: SEN-A-12,          # one member replaces another
     seat: {id: SEN-NEW-2, name: Placeholder member, party: A}}
  - {date: 2027-02-10, chamber: house, vacate: REP-B-31}       # a House seat falls vacant
```

`vacate` names a member of the scenario's composition and adds one vacancy; `seat` is a full
member entry (the same fields as in a composition) and fills one vacancy. Give both to replace a
member. Changes are cumulative, and changes on the same date apply in the order listed. A Senate
change applies to every scenario case whose trial starts on or after its date. A House change
applies to every scenario case whose House vote falls on or after its date; the House votes on the
last day of the case's House phase. Cases with a fixed `p` are not affected.

The distinct dates split the window into roster epochs. Epoch 0 is the scenario's own
composition; epoch *k* starts on the *k*-th date. A scheduled case meets two of them: the epoch in
force on its House vote, for its House gates, and the epoch in force when its trial starts, for its
Senate gates. The vote comes first, so the House epoch is never the later one. P₀ is simulated once
per case and pair of epochs, with the same seed, and fatigue then applies as usual. Without House
changes only the trial's epoch matters. Some consequences:

- **Each chamber votes on its own roster.** A House change dated after a case's House vote does
  not reach it, even though its trial comes later; a Senate change dated before the trial does.
- **P depends on the schedule.** The same case can be worth more or less depending on where it
  sits in the order, and the search may delay a case behind another one so its trial starts after
  a helpful vacancy (the solver never adds idle days: a case still starts as early as its lanes
  allow).
- **A new member needs a probability.** The scenario's `party_priors` for their bloc apply, or
  give `p_pro` on the seat entry. An alignment file has no record of a new member, so they get
  their bloc's mean loadings and a `defection_prior` leaves their prior unadjusted. `impsolver validate --portfolio` resolves every epoch, so an unknown
  `vacate` id, a seat with no vacancy left, or a new member with no prior fails there.
- `LOW_P` uses the highest P₀ over all epochs: a case is dropped only if no roster gives it a
  chance of at least `p_floor`.
- The gate-path and pivot panels describe epoch 0. The plan tables show each slot's own P₀ and
  note the roster dates it used (the House roster's and the Senate roster's when there are House
  changes); the joint removals distribution simulates each trial against its own rosters.
- In the report, `p0_epochs` holds one P₀ per epoch, or with House changes one per pair of
  epochs, flattened: House epoch *h* and Senate epoch *e* sit at *h* × (number of dates + 1) + *e*.
  Each slot gives `epoch` (the trial's) and `house_epoch` (the House vote's).

Pruning has to allow for epochs. Without roster changes, a partial plan that frees the House and
Senate no later than another, with at least the same value, is at least as good for every
continuation. With roster changes that is no longer true: freeing the Senate earlier can put the
next trial before a vacancy that would have helped it. The search therefore prunes such a plan
only when it leads by a margin. Run from the plan with earlier lanes, the same continuation
starts every trial no later, so it can only lose where a case's P rises from one epoch to a later
one. The margin is, for each case not yet scheduled, its largest such rise in fatigued P over the
epochs a later trial can still reach, times its weight. With House changes the same holds for
the House votes, which also come no later, so the margin covers rises from one pair of epochs to a
pair no earlier in either chamber, from the epochs in which the plan frees its first House lane
and the Senate. It is zero once the Senate frees up on or after the last change date (without
House changes), and zero for cases whose P only falls (for example a vacancy among
supporters), so pruning is then as before. The optimistic bound uses each case's best P₀ over all
epochs. With no `roster_changes` the search and its results are unchanged. When P rises after a
change the exact search prunes less: with 10 cases (the exact limit) one search took about 4 s
in testing against 0.5 s without changes, and `portfolio` runs seven (the plan plus six
sensitivity rows).

## Succession

A case can depend on another: if official T is removed, official X's case changes or is
cancelled. For example, a deputy becomes acting head. The plan branches at T's verdict, and the
branches differ only in work that starts after that verdict. House work already begun on a
cancelled case is lost; a replacement case needs fresh House time.

Each branch then picks its own order for the cases whose House work has not started. With at most
six such cases it tries every order and keeps the best, with ties going to the original order;
with more it keeps the original order. A re-ordered branch must keep the House start of every
case whose House work began before the verdict, so re-ordering never revises a decision made
before the verdict. Because the
original order is always one of the options, adapting never lowers expected removals. The
decision tree (`decision_tree` in the JSON, "Succession branches" on the `--html` page) shows each
branch's order and marks the ones re-ordered after the verdict.

## Outputs

The top plans, why any case was left out (`LOW_P`, `NO_FIT`, `EXCLUDED`, `DEPENDENCY_DROPPED`,
`NOT_SELECTED`), sensitivity to fatigue and durations, the succession decision tree, and the
distribution of the number of removals. The joint distribution shares party swings across cases
and follows the same decision tree as the expected value. `--html` writes all of it as a
planning page.

## Tornado chart

For each case built from a scenario, the planning page (and `tornado` in the JSON output) shows
how its probability moves when one input moves one notch and the rest stay as supplied:

- each bloc's party prior, 0.05 down and up on the probability scale at every stage key the bloc
  lists, clipped to [0, 1] (a clipped notch is labelled); a range or Beta prior moves as its
  point value (its mean), which becomes a number in the moved run, so the chart measures the
  point P(removal), not the uncertainty interval;
- `rho`, 0.2 down and up, clipped to [0, 1];
- the portfolio's `fatigue_delta`, 0.2 down and up, with the recommended order held fixed.

The measured value is the case's P in the recommended order: P(removal) alone, then fatigue for
the trials before it in that order's schedule (succession branches are not followed). A case
left out of the plan is measured alone, without a fatigue bar. Every run reuses the scenario's
seed and the portfolio's `draws`, so the member and swing draws are common random numbers: the
base matches the plan, a swing reflects the input rather than Monte Carlo noise, and raising a
bloc's prior can only raise P as long as the bloc's average stays on the same side of 0.5 at
every gate (always, without alignment; with alignment the factor sign follows that side). Bars
are sorted by swing, largest first. Members with an override or their own `p_pro` do not move
with their bloc; a `defection_prior` is re-applied to the moved prior. P(removal) can move either
way with `rho`, so read both ends of its bar.

## Comparing two plans

`impsolver compare-plans A.yaml B.yaml --html out.html` computes two portfolios (or two
scenarios) exactly as `portfolio` (or `simulate`) would, then lines them up: a summary table with
the differences, and each side's plan, per-case odds and tornado charts in two columns that stack
on a phone. Scenarios use `--draws` (default 20,000) and their own seeds; portfolios use their
own `draws`. Mixing a portfolio and a scenario is an error.
