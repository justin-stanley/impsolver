# Good first issues

Small, self-contained changes for a first contribution. Open an issue with the
`good first issue` label (or comment on an existing one) before you start, so two people don't
pick the same one.

1. **`impsolver --version`.** The CLI has no version flag. Add one that prints
   `impsolver <version>` from `impsolver.__version__`, with a test in `tests/test_cli.py`.
2. **Align the backtest's article column.** `impsolver backtest` pads the article label for Roman
   numerals, so a long label such as `judgment` pushes the tally column to the right. Size the
   column to the longest label, and regenerate `docs/examples/generated/backtest.md`.
3. **Clearer wording when a case never reached S2.** The per-article backtest note says
   "ended at S2" for an article with no S2 vote at all (for example an article adopted by the
   House but never tried). Say "did not reach S2" in that case, and add a test.
4. **Cite the right section for the Belknap quote.** The comment in
   `src/impsolver/data/fixtures/belknap-1876.yaml` places the managers' "a change of 5 votes"
   report in Hinds vol. 3 sec. 2467; it is in sec. 2468 (the tallies are in sec. 2467). Fix the
   comment; the test in `tests/test_backtest.py` already cites sec. 2468.

The first list is done: the presiding officer at S2 (#3), `validate --portfolio` (#4),
per-chamber flip caps (#5), week labels on short calendars (#6), the `--allow-absence` example
(#7) and a direct beam-search test (#8).
