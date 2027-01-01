```text
usage: impsolver [-h] [--format {text,json}] [--version]
                 {validate,init,priors,evaluate,flips,simulate,compare,compare-plans,viability,backtest,portfolio,calibrate,score,whip,calendar-page,schema,roster,align}
                 ...

Counts the votes needed to impeach and remove a U.S. official, and estimates the odds of getting
them.

positional arguments:
  {validate,init,priors,evaluate,flips,simulate,compare,compare-plans,viability,backtest,portfolio,calibrate,score,whip,calendar-page,schema,roster,align}
    validate            validate rules, composition, scenario and portfolio files
    init                write a commented starter file (placeholder officials only)
    priors              list or show the prior templates (starting probabilities per role)
    evaluate            deterministic bounds per gate
    flips               minimal changes for the gates to pass
    simulate            copula Monte Carlo
    compare             evaluate one scenario against several compositions
    compare-plans       two portfolios or two scenarios side by side, with tornado sensitivity
    viability           rank the scenarios you supply
    backtest            replay historical roll calls
    portfolio           schedule a portfolio of candidates
    calibrate           check alignment against known crossovers
    score               score crossing predictions on crossover fixtures over a grid of settings
    whip                write, count and use whip sheets (a spreadsheet of where members stand)
    calendar-page       write a web page that fits cases into the session calendar in the browser
    schema              write JSON schemas
    roster              build a composition from Voteview or certified results (see roster --help)
    align               fit alignment loadings from Voteview (see align --help)

options:
  -h, --help            show this help message and exit
  --format {text,json}
  --version             show program's version number and exit
```

### `impsolver validate`

```text
usage: impsolver validate [-h] [--format {text,json}] [--portfolio FILE]
                          [rules] [composition] [scenario]

Check input files without running them. Exits 2 on any error or warning.

positional arguments:
  rules                 built-in rule set name (us-federal) or a YAML path
  composition
  scenario

options:
  -h, --help            show this help message and exit
  --format {text,json}
  --portfolio FILE      also check a portfolio and every scenario its candidates reference
```

### `impsolver init`

```text
usage: impsolver init [-h] [--format {text,json}] [--out FILE] [--force] [--priors NAME]
                      [--pro PARTY] [--con PARTY] [--other PARTY] [--uncertain]
                      {composition,portfolio,scenario}

Write a commented template that validates. composition.yaml, scenario.yaml and portfolio.yaml in
one folder refer to each other.

positional arguments:
  {composition,portfolio,scenario}

options:
  -h, --help            show this help message and exit
  --format {text,json}
  --out FILE            write here instead of standard output
  --force               overwrite an existing --out file
  --priors NAME         scenario only: fill party_priors from a prior template (see `impsolver
                        priors`)
  --pro PARTY           with --priors: the party or parties expected to support the case
  --con PARTY           with --priors: the party or parties expected to oppose it
  --other PARTY         with --priors: any other party in the composition
  --uncertain           with --priors: widen each number p into the range p +/- 0.1
```

### `impsolver priors`

```text
usage: impsolver priors [-h] [--format {text,json}] [--uncertain] [name]

Prior templates give P(member votes PRO) for the roles pro, con and other. With no NAME, list
them. Use one with `impsolver init scenario --priors NAME`.

positional arguments:
  name                  a built-in template name, or a path to a YAML file

options:
  -h, --help            show this help message and exit
  --format {text,json}
  --uncertain           show each number p widened to p +/- 0.1
```

### `impsolver evaluate`

```text
usage: impsolver evaluate [-h] [--format {text,json}] [--path PATH] scenario

positional arguments:
  scenario

options:
  -h, --help            show this help message and exit
  --format {text,json}
  --path PATH
```

### `impsolver flips`

```text
usage: impsolver flips [-h] [--format {text,json}] [--gate GATE] [--path PATH] [--article ARTICLE]
                       [--ilp] [--greedy] [--constraint [CHAMBER:]BLOC<=N] [--exclude ID]
                       [--allow-absence] [--absence-cost ABSENCE_COST] [--per-gate-stance]
                       scenario

positional arguments:
  scenario

options:
  -h, --help            show this help message and exit
  --format {text,json}
  --gate GATE
  --path PATH
  --article ARTICLE
  --ilp                 exact ILP (the default; kept for scripts)
  --greedy              fast greedy heuristic instead of the ILP
  --constraint [CHAMBER:]BLOC<=N
                        cap changes in a bloc: R<=5 counts both chambers, house:R<=5 or
                        senate:R<=5 one
  --exclude ID
  --allow-absence
  --absence-cost ABSENCE_COST
  --per-gate-stance
```

### `impsolver simulate`

```text
usage: impsolver simulate [-h] [--format {text,json}] [--draws DRAWS] [--uncertainty-draws N]
                          [--rho RHO] [--seed SEED] [--path PATH]
                          scenario

positional arguments:
  scenario

options:
  -h, --help            show this help message and exit
  --format {text,json}
  --draws DRAWS         draws (default 100000; per outer draw, default 2000, with
                        uncertainty_draws)
  --uncertainty-draws N
                        outer draws over range/beta priors (overrides the scenario's
                        uncertainty_draws)
  --rho RHO
  --seed SEED
  --path PATH
```

### `impsolver compare`

```text
usage: impsolver compare [-h] [--format {text,json}] --composition COMPOSITION scenario

positional arguments:
  scenario

options:
  -h, --help            show this help message and exit
  --format {text,json}
  --composition COMPOSITION
```

### `impsolver compare-plans`

```text
usage: impsolver compare-plans [-h] [--format {text,json}] [--html OUT] [--draws DRAWS]
                               [--exhaustive]
                               A.yaml B.yaml

Compute two portfolios (or two scenarios) as their own commands would, and show them side by side
with one-notch sensitivity of each case's P(removal).

positional arguments:
  A.yaml
  B.yaml

options:
  -h, --help            show this help message and exit
  --format {text,json}
  --html OUT            also write a self-contained comparison page
  --draws DRAWS         draws per run for scenarios (portfolios use their own draws)
  --exhaustive          exhaustive portfolio search
```

### `impsolver viability`

```text
usage: impsolver viability [-h] [--format {text,json}] [--target-p TARGET_P] [--max-gap MAX_GAP]
                           [--draws DRAWS]
                           scenarios [scenarios ...]

positional arguments:
  scenarios

options:
  -h, --help            show this help message and exit
  --format {text,json}
  --target-p TARGET_P
  --max-gap MAX_GAP
  --draws DRAWS
```

### `impsolver backtest`

```text
usage: impsolver backtest [-h] [--format {text,json}] [fixtures ...]

positional arguments:
  fixtures

options:
  -h, --help            show this help message and exit
  --format {text,json}
```

### `impsolver portfolio`

```text
usage: impsolver portfolio [-h] [--format {text,json}] [--exhaustive] [--solver {beam,mip,cp}]
                           [--time-limit SECONDS] [--html OUT]
                           file

positional arguments:
  file

options:
  -h, --help            show this help message and exit
  --format {text,json}
  --exhaustive
  --solver {beam,mip,cp}
                        beam: the default search; mip: exact mixed-integer program; cp: exact CP-
                        SAT model (needs `pip install impsolver[cp]`), for long windows; mip and
                        cp fall back to beam
  --time-limit SECONDS  time limit for each exact solve: CPU time for mip, wall time for cp
                        (default 60)
  --html OUT            also write a self-contained HTML planning page
```

### `impsolver calibrate`

```text
usage: impsolver calibrate [-h] [--format {text,json}] --alignment ALIGNMENT
                           [--min-votes MIN_VOTES] [--permutations PERMUTATIONS] [--seed SEED]
                           [fixture]

positional arguments:
  fixture               crossover fixture (default: the built-in 2021 crossovers)

options:
  -h, --help            show this help message and exit
  --format {text,json}
  --alignment ALIGNMENT
  --min-votes MIN_VOTES
  --permutations PERMUTATIONS
  --seed SEED
```

### `impsolver score`

```text
usage: impsolver score [-h] [--format {text,json}] --alignment ALIGNMENT [--beta B,B,...]
                       [--rho R,R,...] [--weight W,W,...] [--base-rate BASE_RATE]
                       [--min-votes MIN_VOTES] [--draws DRAWS] [--seed SEED] [--top TOP]
                       [--marginal-only]
                       [fixtures ...]

Brier and log scores of per-member crossing predictions on crossover fixtures, over a grid of beta
(defection prior), rho and alignment weight, and one kappa per alignment file. Reports the best
settings and, with several events, leave-one-event-out scores. It never changes defaults.

positional arguments:
  fixtures              crossover fixtures (default: every built-in fixture)

options:
  -h, --help            show this help message and exit
  --format {text,json}
  --alignment ALIGNMENT
                        alignment file; repeat with files fitted at other kappa values (impsolver
                        align --kappa K)
  --beta B,B,...
  --rho R,R,...
  --weight W,W,...      alignment weights to try
  --base-rate BASE_RATE
                        crossing base rate for every event (default: each event's observed share)
  --min-votes MIN_VOTES
  --draws DRAWS         importance draws per event
  --seed SEED
  --top TOP             conditional settings to list
  --marginal-only       skip the conditional (rho, weight, kappa) grid
```

### `impsolver whip`

```text
usage: impsolver whip [-h] {new,count,page,apply} ...

A whip sheet is a CSV file with one row per member and a position: yes, lean yes, undecided, lean
no, no, present, absent, seat vacant, or blank. A position is about the case: yes means the member
votes to move it forward, which is nay on a motion to table or dismiss.

positional arguments:
  {new,count,page,apply}
    new                 write a blank sheet with every member of one chamber
    count               count a sheet at one gate and show the shortfall
    page                write a web page that counts sheets in the browser
    apply               put a sheet's positions into a scenario

options:
  -h, --help            show this help message and exit
```

### `impsolver calendar-page`

```text
usage: impsolver calendar-page [-h] [--format {text,json}] [--out FILE] [--force] [calendar]

positional arguments:
  calendar              built-in name or file (default us-2027)

options:
  -h, --help            show this help message and exit
  --format {text,json}
  --out FILE            write here instead of standard output
  --force               overwrite an existing --out file
```

### `impsolver schema`

```text
usage: impsolver schema [-h] [--format {text,json}] [--out OUT]

options:
  -h, --help            show this help message and exit
  --format {text,json}
  --out OUT
```
