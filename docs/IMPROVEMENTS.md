# Improvements backlog

Findings from reading `feed_quality_gate/`, `tests/`, `examples/`,
`rules.example.yaml`, `README.md` and `.github/workflows/ci.yml` on 2026-10-09.
Each item was verified against the actual code, not assumed from an older
note. Tick an item in place (`[x] ... (done YYYY-MM-DD)`) when it ships, in
the same PR that fixes it.

- [x] **`to_markdown()` doesn't escape feed-derived text, so a `|` or newline
  corrupts the table.** (done 2026-10-09) `per_source_completeness`'s message
  is built straight from the feed's own source-column values
  (`checks.py::check_per_source_completeness`), so a source name containing a
  literal `|` (e.g. `"Acme | Legacy Feed"`) splits one logical cell into
  extra columns, and a newline ends the row early and corrupts every row
  rendered after it. `to_html()` already escapes this exact class of
  untrusted content for this exact reason (see its docstring and
  `test_html_escapes_untrusted_feed_content`); `to_markdown()`, whose own
  docstring says it's "for pasting into a findings file or a PR body," had no
  equivalent guard. Fixed with a `_md_escape()` helper in
  `feed_quality_gate/report.py` applied to each row's `name`/`message`.
  Verify: `pytest tests/test_gate.py -k test_markdown_escapes` - the new test
  was confirmed to fail against the pre-fix code (`git stash` the fix and
  re-run) before being restored.

- [x] **`check_freshness`/`evaluate(..., now=...)` crashes with a raw
  `TypeError` on a timezone-naive `now`.** (done 2026-10-14) Fixed with
  `checks.py::as_utc()`, used by both `check_freshness` and `evaluate()`: a
  naive `now` is treated as UTC (the same assumption `pd.to_datetime(...,
  utc=True)` already makes for the feed's naive timestamps), an aware one is
  converted to UTC. `evaluate()` normalising too also stops
  `FeedReport.to_dict()` reading a naive `evaluated_at` as machine-local time.
  Regression tests in `tests/test_checks.py::TestFreshness` and
  `tests/test_gate.py::TestEvaluate` fail (3 of 4) against the pre-fix code.
  Original finding: `now` is typed `datetime | None`
  with nothing in the signature or docstring saying it must be tz-aware, but
  `checks.py::check_freshness` does `pd.Timestamp(now).tz_convert("UTC")`,
  which raises `TypeError: Cannot convert tz-naive Timestamp, use
  tz_localize to localize` for any naive value - a confusing crash instead of
  a readable error, for a parameter every caller of the public `evaluate()`/
  `gate()` API can pass. Reproduced directly:
  `check_freshness(df, FreshnessRule(), "scraped_at", now=datetime(2026, 1, 2))`
  (no `tzinfo`) raises instead of returning a `CheckResult`. Fix should
  either localize a naive `now` to UTC with a clear assumption stated, or
  raise a `RulesError`-style message naming the problem. Verify: add a test
  passing a naive `now` and assert a clean result or a readable error, not a
  bare pandas `TypeError`.

- [x] **`stuck_value_cluster` detection is still not built.** (done
  2026-11-20) New `checks.py::check_stuck_value_cluster` and
  `rules.py::StuckValueClusterRule` (off by default; `column`, `max_share`,
  `min_cluster_rows`, `severity` default `warn`), wired into `evaluate()`
  and documented in `rules.example.yaml`. Blanks are ignored and text is
  compared stripped; nothing is quarantined (feed-level signal). Tests:
  `tests/test_checks.py::TestStuckValueCluster` and
  `tests/test_gate.py::TestStuckValueClusterInEvaluate` - the 20-of-50
  rows at 9.99 fixture fails only the new check. Original finding: verified by
  reading `feed_quality_gate/checks.py` end to end and grepping the whole
  tree for "stuck"/"cluster" - the only occurrence is the one line in
  `README.md`'s "Not built yet" list. This is a real, not stale, backlog
  item: it would flag N rows sharing one suspicious value (e.g. the same
  price repeated across unrelated products - a common scraper-fallback
  symptom), which none of the three shipped checks (`freshness`,
  `completeness`, `per_source_completeness`) catch. Verify once built: a
  fixture with, say, 20 distinct products all priced at exactly the same
  value should fail the new check while passing every existing one.

- [x] **`_read_feed`'s `.parquet`/`.pq` and `.json`/`.jsonl` branches have
  zero test coverage.** (done 2026-11-25) `feed_quality_gate/cli.py::_read_feed` has four
  format branches; `tests/test_rules_and_cli.py` only ever writes and reads
  back a `.csv` feed (`_write_feed` always writes `pd.DataFrame.to_csv`). A
  regression in the JSON or Parquet branch - wrong `lines=` value, wrong
  pandas call - would ship silently. (Parquet needs the optional `[parquet]`
  extra; CI would need to install it for that one test, same pattern the
  Shopify-style optional-extra problem in this portfolio's sibling repos
  solves by scoping the extra to one job/step.) Verify: add CLI tests that
  round-trip a feed through `.json` and (marked to skip without `pyarrow`)
  `.parquet`.
  *Partly done 2026-10-23:* `.json`, `.jsonl` and the unsupported-extension
  error are now covered (`TestReadFeedFormats`); `.parquet` is still open.
  *Done 2026-11-25:* `pyarrow` added to the `[dev]` extra (CI installs
  `.[dev]`), and `TestReadFeedFormats` now round-trips `.parquet` and `.pq`
  feeds plus a failing Parquet feed (null price must reach the checks). No
  skip marker: the tests fail without pyarrow instead of hiding.

- [x] **`gate()`'s row split quarantines every row sharing a duplicated
  `id_column` value, not just the offending one.** (done 2026-10-26) Fixed
  with `checks.py::quarantine_mask()`, a row-aligned boolean mask that both
  `quarantine_ids_for()` and `gate()` now use, so the split no longer matches
  quarantined *ids* back against the frame. The same fix covers the
  no-`id_column` fallback, which had the identical defect on a non-unique
  index. Regression tests `test_duplicated_id_keeps_the_good_row_clean` and
  `test_duplicated_index_without_id_column_keeps_the_good_row_clean` in
  `tests/test_gate.py::TestGateSplit` both fail against the pre-fix code.
  `report.quarantined_ids` is unchanged (still the ids of the bad rows).
  Original finding: `gate()` selects bad rows
  with `df[id_col].isin(report.quarantined_ids)` (`feed_quality_gate/gate.py`).
  Reproduced: a feed with two rows both `product_id="P1"`, one with a null
  price (correctly quarantined) and one fully valid, puts *both* rows in
  `held` and *neither* in `clean` - the valid `P1` row is wrongly excluded
  from the clean partition solely because it shares an id with a bad row.
  `rules.example.yaml` documents `id_column` only as "used to name offending
  rows," not as a uniqueness assumption, so this is a real, silent
  correctness gap for any feed whose id column isn't actually unique. Verify:
  a fixture with a duplicated id where only one of the two rows is bad should
  keep the good one in `clean`, e.g. by splitting on index positions matched
  to quarantined index values rather than quarantined id values.

- [x] **`check_freshness` passes a stale feed when any one timestamp is in
  the future.** (done 2026-11-11) Rows dated more than
  `freshness.future_tolerance_hours` (default 1h, for clock skew) after `now`
  are now left out of the age, counted in `details["future_rows"]` and named
  in the message; a feed whose every timestamp is in the future fails.
  Regression tests in `tests/test_checks.py::TestFreshness` (5, all failing
  against the pre-fix code). Original finding: it takes `ts.max()` and computes `age_days = now - newest`
  with no lower bound (`feed_quality_gate/checks.py::check_freshness`), so a
  single mis-parsed or clock-skewed row (e.g. `2099-01-01`, or a day/month
  swap landing next year) makes the newest row "-26419.0d old" and the check
  passes, however stale every other row is. That is exactly the silent-stale
  failure the check exists to catch, hidden by one bad value. Reproduced
  2026-10-26: nine rows at `2026-07-01` plus one at `2099-01-01`, `now =
  2026-09-02`, returns `passed=True`. Fix idea: ignore (and count/report)
  timestamps beyond `now` plus a small skew allowance, or fail with a
  message naming them. Verify: that fixture should fail freshness.

- [x] **Unknown keys in a rules file are silently ignored.** (done 2026-11-16)
  Every rules model now inherits `rules.py::_StrictModel`
  (`extra="forbid"`), and `load_rules` reports the key's dotted path as
  "unknown key". Regression tests
  `tests/test_rules_and_cli.py::TestRuleLoading::test_unknown_keys_are_rejected_by_name`
  (4 cases) and `test_cli_exits_2_on_a_misspelt_key` all fail against the
  pre-fix code. Original finding: none of the
  pydantic models in `feed_quality_gate/rules.py` set
  `model_config = ConfigDict(extra="forbid")`, so a typo is dropped and the
  default applies: `freshnes: {max_age_days: 1}` leaves the 7-day default
  in force, and `price: {quarantine_rows: false}` still quarantines.
  Reproduced 2026-10-26 via `Rules.from_mapping`. A config mistake should be
  exit code 2 with a readable `RulesError` (the README's own contract), not a
  gate that quietly runs with different tolerances than the file says.
  Verify: `load_rules` on a file with a misspelt key raises `RulesError`
  naming it; `rules.example.yaml` still loads.

- [x] **A feed with zero rows passes every check except freshness.**
  (done 2026-11-27) New `checks.py::check_row_count` and
  `rules.py::RowCountRule` (`row_count:` block, on by default, `min_rows: 1`,
  severity `fail`), run first in `evaluate()` and documented in
  `rules.example.yaml`. Regression tests
  `tests/test_gate.py::TestEmptyFeed::test_empty_feed_fails_the_gate_without_freshness`
  and `tests/test_rules_and_cli.py::TestCli::test_header_only_feed_fails_with_freshness_off`
  both fail against the pre-fix code; unit tests in
  `tests/test_checks.py::TestRowCount`. Original finding:
  `checks.py::check_column_completeness` computes `ratio = count / total if
  total else 0.0`, so an empty feed is "0/0 rows (0.0%) missing" and passes;
  `check_per_source_completeness` returns `passed=True` on `df.empty`. Only
  `check_freshness` fails an empty feed. Reproduced 2026-11-16: a header-only
  CSV with `freshness.enabled: false` and a `price` completeness rule prints
  `score: 100/100`, `gate: PASSED`, exit 0. An empty extract is the most
  common way a scraper or export dies, and a gate configured without a
  timestamp waves it through. Verify: that fixture should exit 1 (a
  `fail`-severity result naming the empty feed), with the existing
  per-check tests unchanged.

- [x] **A missing or unreadable input file exits 1, the "data failed" code.** (done 2026-12-04)
  `cli.py::check` calls `_read_feed(input)` with no error handling, and the
  `--input` option does not set `exists=True`. Reproduced 2026-11-16:
  `fqg check -i nope.csv -r rules.yaml` prints a `FileNotFoundError`
  traceback and exits 1, which the README's exit-code table defines as "a
  `fail`-severity check failed". A pipeline cannot tell a bad feed from a
  wrong path. Rules-file problems already exit 2 with a one-line message.
  Verify: a CLI test with a non-existent `-i` path expects exit 2 and a
  message naming the path, not a traceback; the same for an unsupported
  extension (currently `typer.BadParameter`, check its exit code too).
  Fixed: `cli.py::_load_feed_or_exit` turns a missing file, a directory, a
  permission error, an unsupported extension or a pandas `ParserError` into a
  one-line message naming the path and exit 2, for both `check` and `init`.
  Covered by four CLI tests in `tests/test_rules_and_cli.py`.

- [x] **`fqg init` drafts a full rules file from a header-only sample and
  exits 0.** (done 2026-12-09) `cli.py::init` now refuses a sample with no
  rows: one line naming the path, exit 2, no file written and nothing on
  stdout. Regression tests `tests/test_init.py::TestInitOnAnEmptySample`
  (2 of 3 fail against the pre-fix code; the third pins that a one-row
  sample still drafts). Original finding: `draft.py::_column_rule` computes the blank ratio as `0.0` when
  `len(df)` is 0, so every column is written as "missing on 0.0% of sample
  rows" with a strict `max_null_ratio: 0.02` and `quarantine: true`, as if
  the sample had proved them always populated. Reproduced 2026-11-27: a CSV
  holding only `product_id,price,scraped_at` gives a complete draft and exit
  0. A rules file guessed from zero rows reads exactly like one guessed from
  a thousand. Verify: `fqg init` on a header-only CSV exits 2 with a message
  saying the sample has no rows, and writes no file.

- [x] **`--clean` / `--quarantine` CSVs rewrite id and code columns.**
  (done 2026-12-11) The checks still run on the type-inferred frame, but
  `cli.py::_rows_as_written` re-reads a CSV feed as plain text
  (`dtype=str, keep_default_na=False`) and writes the split rows from that,
  selected by position, so `007`, `0612345678901`, `9.90` and a literal `NA`
  come out exactly as they went in. Regression test
  `tests/test_rules_and_cli.py::TestCli::test_clean_and_quarantine_csvs_keep_values_as_written`
  fails against the pre-fix code. Original finding:
  `cli.py::_read_feed` calls `pd.read_csv(path)` with default type
  inference, so a column of zero-padded ids or EANs is read as integers and
  written back without the zeros. Reproduced 2026-11-27: `product_id`
  `007`/`010` and `ean` `0612345678901` come out of `--clean` as `7`/`10`
  and `612345678901`. The README says this gate "validates and never
  transforms"; a consumer joining the clean file back on `product_id` would
  silently miss every padded id. Verify: a CLI test round-trips a CSV with
  padded ids and EANs through `--clean` and `--quarantine` unchanged (for
  example by reading CSV with `dtype=str` or `keep_default_na`-aware string
  dtype, then checking the numeric checks still see numbers where needed).

- [x] **A zero-byte CSV, malformed JSON or corrupt Parquet file still exits 1
  with a traceback.** (done 2026-12-16) `_load_feed_or_exit` now catches
  `ValueError`, the common base of `ParserError`, `EmptyDataError`,
  `read_json`'s error, pyarrow's `ArrowInvalid` and `UnicodeDecodeError`, and
  prints `<path>: could not parse feed: <reason>` with exit 2. Regression test
  `tests/test_rules_and_cli.py::TestCli::test_unparseable_feed_exits_two_naming_the_path`
  (8 cases, `check` and `init`) fails 8 of 8 against the pre-fix code.
  Original finding: `cli.py::_load_feed_or_exit` catches
  `pd.errors.ParserError` but not `pd.errors.EmptyDataError` (a `ValueError`
  subclass), the `ValueError` `pd.read_json` raises on bad JSON, or pyarrow's
  `ArrowInvalid`. Reproduced 2026-12-09: `fqg check` on an empty `.csv`
  (`EmptyDataError: No columns to parse from file`), on `{not json` saved as
  `.json`, and on a text file saved as `.parquet` all print a traceback and
  exit 1, the "a fail-severity check failed" code; `fqg init` does the same.
  The README's exit-code table already promises exit 2 for an unparseable
  feed. Verify: CLI tests for each of the three files expect exit 2 and a
  one-line message naming the path, for both `check` and `init`.

- [x] **A misspelt `id_column` silently names offending rows by position.** (done 2026-12-18)
  Fixed: new `check_id_column` runs whenever `id_column` is set and fails,
  naming the column, when the feed lacks it. Regression tests in
  `tests/test_gate.py::TestIdColumn`.
  `checks.py::_row_ids` falls back to the frame index when `id_column` is not
  in the feed, and nothing reports it. A missing `timestamp_column` or
  completeness column already fails with a "not present in the feed"
  message; a missing `id_column` does not. Reproduced 2026-12-09:
  `id_column: productid` against `examples/sample_feed.csv` (column
  `product_id`) runs normally and `quarantined_ids` holds row numbers, which a
  downstream job would match against real product ids. Verify: a rules file
  whose `id_column` is absent from the feed produces a visible result (a
  `fail` or at least a `warn` naming the column), and quarantined ids are not
  silently positional.

- [x] **The JSON report's `quarantined_ids` drops leading zeros from CSV ids.** (done 2026-12-23: `check` reads the configured `id_column` as text)
  The `--clean`/`--quarantine` files keep ids verbatim since 2026-12-11, but
  the checks still read the CSV with type inference, so `_row_ids` returns
  the inferred value. Reproduced 2026-12-11: a CSV row `007,,<ts>` with a
  required `price` gives `"quarantined_ids": [7]` in `--report`, while the
  quarantine CSV says `007`; the same applies to sample ids in each check's
  message. A consumer matching the report's ids against the feed misses
  them. Fix idea: read the configured `id_column` as text (`dtype={id_column:
  str}`) in `check`; note this turns existing numeric ids in the JSON from
  `1` to `"1"`, so say so in the README. Verify: that fixture reports
  `["007"]`.

- [x] **`per_source_completeness` double-counts offending ids on a non-unique index.** (done 2026-12-25: rows are grouped and selected by position, so a repeated index label no longer pulls the valid row in; regression tests `tests/test_checks.py::TestPerSourceCompleteness::test_non_unique_index_*` fail against the pre-fix code)
  `checks.py::check_per_source_completeness` collects offending rows with
  `df.loc[sub.index[sub["__blank"]]]`, i.e. by index *label*. On a frame
  whose index repeats a label (the library API accepts any frame; `gate()`
  was already fixed for this on 2026-10-26), every row sharing the label is
  picked up. Reproduced 2026-12-18: index `[0, 0, 1]`, prices
  `[1, None, 3]`, sources `[a, a, b]` gives `count=1` but
  `offending=[0, 0]` - the good row is reported alongside the bad one.
  Verify: that fixture reports exactly one offending id; select by position
  (a boolean mask aligned with `df`) instead of by label.

- [x] **Freshness ignores unparseable timestamps unless every one is junk.** (done 2027-01-01: `check_freshness` now counts present-but-unparseable values, names them in the message and adds `unparseable_rows` to `details`; blank cells are not counted; verdict unchanged; regression tests `tests/test_checks.py::TestFreshness::test_*unparseable*` fail against the pre-fix code)
  `check_freshness` coerces the timestamp column with `errors="coerce"` and
  only reports when *all* values are NaT. Reproduced 2026-12-18: values
  `["2026-12-17", "garbage", "n/a", "x"]` pass as "1.0d old" with no mention
  that 3 of 4 rows had no usable date - the same silent partial failure the
  check already reports for future-dated rows (`future_rows`). Verify: the
  message and `details` carry an `unparseable_rows` count when some (not
  all) timestamps fail to parse; the verdict itself can stay unchanged.

- [ ] **`stuck_value_cluster` crashes on a non-unique index.**
  `checks.py::check_stuck_value_cluster` marks clustered rows with
  `in_cluster[values.index[...]] = True`, a label assignment. Reproduced
  2026-12-25: index `[0, 0, 1, 2, 2]`, prices `[9.99, 1.0, 9.99, 9.99, None]`,
  `max_share: 0.5`, `min_cluster_rows: 3` raises pandas `InvalidIndexError:
  Reindexing only valid with uniquely valued Index objects` instead of
  returning a result - the same non-unique-index class `gate()` and
  `per_source_completeness` were fixed for. `evaluate()` would crash with it.
  Verify: that fixture returns a failing result with `count == 3` and
  `offending` naming exactly the three 9.99 rows; build the mask by position.

- [ ] **JSON feeds still lose leading zeros in `quarantined_ids`.**
  `cli.py::_read_feed` reads the configured `id_column` as text only for CSV;
  the `.json`/`.jsonl` branch calls `pd.read_json` with its default dtype
  inference, which turns the string `"007"` into the integer `7`. Reproduced
  2026-12-25: a `.json` feed with `"product_id": "007"` and a null required
  `price` gives `"quarantined_ids": [7]` in `--report`. The 2026-12-23 fix
  for CSV says ids are labels, not numbers; JSON was left out. Verify: that
  fixture reports `["007"]` (e.g. `dtype={id_column: str}` in `read_json`).

- [ ] **Freshness mis-reads a feed whose timestamps mix ISO formats.**
  `checks.py::check_freshness` calls `pd.to_datetime(..., errors="coerce",
  utc=True)` without `format="mixed"`, so pandas infers one format from the
  first value and coerces every differently-shaped value to NaT.
  `draft.py` already passes `format="mixed"` for the same reason. Reproduced
  2027-01-01 (pandas 3.1.2, `now` = 2027-01-01): values `["2026-11-01",
  "2026-12-31T10:00:00Z", "2026-12-31 09:00:00+01:00"]` with `max_age_days: 7`
  fail as "61.0d old" with "2 row(s) with an unparseable timestamp" - a fresh
  feed rejected as stale because its first row is date-only. Verify: that
  fixture passes with `unparseable_rows == 0` and `newest` on 2026-12-31;
  real junk (`"garbage"`) is still counted as unparseable.
