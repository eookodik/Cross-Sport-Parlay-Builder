# Production report snapshots

The nine `*-Scoring-Model.md` and `*-Player-Props.md` files are unmodified
`results/README.md` responses downloaded from the corresponding `eookodik`
repositories on `main` on January 1, 2027 using:

```sh
gh api "repos/eookodik/$repo/contents/results/README.md?ref=main" \
  -H 'Accept: application/vnd.github.raw+json'
```

`tests/test_daily_slate.py` parses these snapshots with a fixed Eastern timestamp
and runs the build entrypoint without HTTP or changes to the real report/cache.
The CBB notice and NFL prop placeholder tables deliberately contain zero plays.
The CFB, NHL, and Soccer snapshots include future-dated rows; their dates must
remain intact. Duplicate NFL selections in summary/full-slate tables are emitted
only once, and NHL under tables and ranked parlay tables remain excluded.

Run the offline regressions with:

```sh
python3 -m unittest discover -s tests -p test_daily_slate.py
```
