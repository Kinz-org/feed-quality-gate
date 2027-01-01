"""Tests for the individual checks."""

from __future__ import annotations

from datetime import UTC, timedelta, timezone

import pandas as pd
import pytest

from feed_quality_gate.checks import (
    check_column_completeness,
    check_freshness,
    check_per_source_completeness,
    check_row_count,
    check_stuck_value_cluster,
    quarantine_ids_for,
)
from feed_quality_gate.models import Severity
from feed_quality_gate.rules import (
    ColumnRule,
    FreshnessRule,
    PerSourceCompletenessRule,
    RowCountRule,
    StuckValueClusterRule,
)


class TestRowCount:
    def test_empty_feed_fails(self, clean_feed):
        r = check_row_count(clean_feed.iloc[0:0], RowCountRule())
        assert not r.passed
        assert r.severity is Severity.FAIL
        assert "empty" in r.message
        assert r.details == {"row_count": 0, "min_rows": 1}

    def test_non_empty_feed_passes_by_default(self, clean_feed):
        r = check_row_count(clean_feed, RowCountRule())
        assert r.passed
        assert r.details["row_count"] == len(clean_feed)

    def test_min_rows_threshold(self, clean_feed):
        three = clean_feed.head(3)
        assert check_row_count(three, RowCountRule(min_rows=3)).passed
        r = check_row_count(three, RowCountRule(min_rows=4))
        assert not r.passed
        assert "3 row(s); at least 4 required" in r.message

    def test_severity_comes_from_the_rule(self, clean_feed):
        rule = RowCountRule(severity=Severity.WARN)
        assert check_row_count(clean_feed.iloc[0:0], rule).severity is Severity.WARN


class TestFreshness:
    def test_fresh_feed_passes(self, clean_feed, rules, now):
        r = check_freshness(clean_feed, rules.freshness, "scraped_at", now=now)
        assert r.passed
        assert r.details["age_days"] < 1

    def test_stale_feed_fails_with_age_in_the_message(self, stale_feed, rules, now):
        r = check_freshness(stale_feed, rules.freshness, "scraped_at", now=now)
        assert not r.passed
        assert r.severity is Severity.FAIL
        assert round(r.details["age_days"]) == 33
        assert "33.0d old" in r.message

    def test_boundary_is_inclusive(self, clean_feed, now):
        """Exactly at the limit passes; a hair over does not."""
        rule = FreshnessRule(max_age_days=7)
        df = clean_feed.copy()

        df["scraped_at"] = now - timedelta(days=7)
        assert check_freshness(df, rule, "scraped_at", now=now).passed

        df["scraped_at"] = now - timedelta(days=7, seconds=1)
        assert not check_freshness(df, rule, "scraped_at", now=now).passed

    def test_missing_timestamp_column_fails_loudly(self, clean_feed, rules, now):
        """A dropped column must not be read as 'no staleness detected'."""
        df = clean_feed.drop(columns=["scraped_at"])
        r = check_freshness(df, rules.freshness, "scraped_at", now=now)
        assert not r.passed
        assert "not present" in r.message

    def test_unconfigured_timestamp_column_fails(self, clean_feed, rules, now):
        r = check_freshness(clean_feed, rules.freshness, None, now=now)
        assert not r.passed
        assert "no `timestamp_column`" in r.message

    def test_empty_feed_fails(self, clean_feed, rules, now):
        r = check_freshness(clean_feed.iloc[0:0], rules.freshness, "scraped_at", now=now)
        assert not r.passed
        assert "empty" in r.message

    def test_one_future_timestamp_does_not_hide_a_stale_feed(self, clean_feed, now):
        """A single clock-skewed or mis-parsed row must not become 'newest'.

        Taking the max over every timestamp let one ``2099-01-01`` row make a
        feed whose real rows are all weeks old read as "-26000d old" and pass.
        """
        rule = FreshnessRule(max_age_days=7)
        df = clean_feed.copy()
        df["scraped_at"] = now - timedelta(days=33)
        df.loc[df.index[0], "scraped_at"] = pd.Timestamp("2099-01-01", tz="UTC")

        r = check_freshness(df, rule, "scraped_at", now=now)

        assert not r.passed
        assert round(r.details["age_days"]) == 33
        assert r.details["future_rows"] == 1
        assert "in the future" in r.message

    def test_future_rows_are_reported_but_a_fresh_feed_still_passes(
        self, clean_feed, now
    ):
        rule = FreshnessRule(max_age_days=7)
        df = clean_feed.copy()
        df["scraped_at"] = now - timedelta(hours=2)
        df.loc[df.index[0], "scraped_at"] = now + timedelta(days=400)

        r = check_freshness(df, rule, "scraped_at", now=now)

        assert r.passed
        assert r.details["future_rows"] == 1
        assert 0 < r.details["age_days"] < 1
        assert "in the future" in r.message

    def test_small_clock_skew_is_tolerated(self, clean_feed, now):
        """A row a few minutes ahead of ``now`` is skew, not a bad value."""
        rule = FreshnessRule(max_age_days=7)
        df = clean_feed.copy()
        df["scraped_at"] = now + timedelta(minutes=5)

        r = check_freshness(df, rule, "scraped_at", now=now)

        assert r.passed
        assert r.details["future_rows"] == 0
        assert "in the future" not in r.message

    def test_every_timestamp_in_the_future_fails(self, clean_feed, now):
        rule = FreshnessRule(max_age_days=7)
        df = clean_feed.copy()
        df["scraped_at"] = pd.Timestamp("2099-01-01", tz="UTC")

        r = check_freshness(df, rule, "scraped_at", now=now)

        assert not r.passed
        assert r.details["future_rows"] == len(df)
        assert "in the future" in r.message

    def test_future_tolerance_is_configurable(self, clean_feed, now):
        df = clean_feed.copy()
        df["scraped_at"] = now - timedelta(days=33)
        df.loc[df.index[0], "scraped_at"] = now + timedelta(hours=3)

        strict = check_freshness(
            df, FreshnessRule(max_age_days=7, future_tolerance_hours=1), "scraped_at", now=now
        )
        lenient = check_freshness(
            df, FreshnessRule(max_age_days=7, future_tolerance_hours=6), "scraped_at", now=now
        )

        assert not strict.passed
        assert strict.details["future_rows"] == 1
        assert lenient.passed
        assert lenient.details["future_rows"] == 0

    def test_partly_unparseable_timestamps_are_reported(self, now):
        """Regression: junk timestamps were silent unless every one was junk."""
        rule = FreshnessRule(max_age_days=7)
        newest = (now - timedelta(days=1)).isoformat()
        df = pd.DataFrame({"scraped_at": [newest, "garbage", "n/a", "x"]})

        r = check_freshness(df, rule, "scraped_at", now=now)

        assert r.passed  # the verdict still rests on the rows that did parse
        assert r.details["unparseable_rows"] == 3
        assert "3 row(s) with an unparseable timestamp" in r.message

    def test_blank_timestamps_are_not_counted_as_unparseable(self, now):
        rule = FreshnessRule(max_age_days=7)
        newest = (now - timedelta(days=1)).isoformat()
        df = pd.DataFrame({"scraped_at": [newest, None, "", "  "]})

        r = check_freshness(df, rule, "scraped_at", now=now)

        assert r.passed
        assert r.details["unparseable_rows"] == 0
        assert "unparseable" not in r.message

    def test_clean_feed_reports_zero_unparseable_rows(self, clean_feed, rules, now):
        r = check_freshness(clean_feed, rules.freshness, "scraped_at", now=now)
        assert r.details["unparseable_rows"] == 0
        assert "unparseable" not in r.message

    def test_unparseable_rows_reported_when_the_rest_is_in_the_future(self, now):
        rule = FreshnessRule(max_age_days=7)
        df = pd.DataFrame({"scraped_at": ["2099-01-01", "garbage"]})

        r = check_freshness(df, rule, "scraped_at", now=now)

        assert not r.passed
        assert r.details["future_rows"] == 1
        assert r.details["unparseable_rows"] == 1
        assert "1 row(s) with an unparseable timestamp" in r.message

    def test_naive_now_is_treated_as_utc_not_a_crash(self, clean_feed, rules, now):
        """Regression: a tz-naive ``now`` raised a bare pandas TypeError."""
        naive = now.astimezone(UTC).replace(tzinfo=None)
        aware = check_freshness(clean_feed, rules.freshness, "scraped_at", now=now)
        r = check_freshness(clean_feed, rules.freshness, "scraped_at", now=naive)
        assert r.passed
        assert r.details["age_days"] == aware.details["age_days"]

    def test_naive_now_still_detects_a_stale_feed(self, stale_feed, rules, now):
        naive = now.astimezone(UTC).replace(tzinfo=None)
        r = check_freshness(stale_feed, rules.freshness, "scraped_at", now=naive)
        assert not r.passed
        assert round(r.details["age_days"]) == 33

    def test_non_utc_aware_now_is_converted(self, clean_feed, rules, now):
        """An aware ``now`` in another zone is the same instant, same age."""
        shifted = now.astimezone(timezone(timedelta(hours=1)))
        aware = check_freshness(clean_feed, rules.freshness, "scraped_at", now=now)
        r = check_freshness(clean_feed, rules.freshness, "scraped_at", now=shifted)
        assert r.details["age_days"] == aware.details["age_days"]

    def test_unparseable_timestamps_fail(self, clean_feed, rules, now):
        df = clean_feed.copy()
        df["scraped_at"] = "not-a-date"
        r = check_freshness(df, rules.freshness, "scraped_at", now=now)
        assert not r.passed
        assert "parseable" in r.message


class TestCompleteness:
    def test_complete_column_passes(self, clean_feed):
        r = check_column_completeness(
            clean_feed, "price", ColumnRule(max_null_ratio=0.02), "product_id"
        )
        assert r.passed
        assert r.count == 0

    def test_blank_strings_count_as_missing(self, holey_feed):
        """None, "" and "   " are all a missing price in a scraped feed."""
        r = check_column_completeness(
            holey_feed, "price", ColumnRule(max_null_ratio=0.02), "product_id"
        )
        assert not r.passed
        assert r.count == 3
        assert r.ratio == 3 / 50
        assert set(r.offending) == {"P000", "P001", "P002"}

    def test_tolerance_is_respected(self, holey_feed):
        """The same 6% passes when the rule tolerates 10%."""
        r = check_column_completeness(
            holey_feed, "price", ColumnRule(max_null_ratio=0.10), "product_id"
        )
        assert r.passed
        assert r.count == 3

    def test_absent_column_is_a_failure_not_a_skip(self, clean_feed):
        df = clean_feed.drop(columns=["price"])
        r = check_column_completeness(df, "price", ColumnRule(), "product_id")
        assert not r.passed
        assert r.details["missing_column"] is True

    def test_offending_sample_is_truncated(self, clean_feed):
        df = clean_feed.copy()
        df["price"] = None
        r = check_column_completeness(df, "price", ColumnRule(), "product_id")
        assert r.count == 50
        assert len(r.offending) == 10


class TestBlankDetectionAcrossDtypes:
    """Regression guard for the pandas 2.x `object` vs 3.x `str` dtype split.

    A hand-built frame can be coerced to whichever dtype the code expects, which
    is how the original bug hid: whitespace-only values were only detected when
    the column happened to be `object`. These go through the real read path.
    """

    def test_whitespace_detected_when_read_from_csv(self, tmp_path):
        p = tmp_path / "f.csv"
        p.write_text(
            "product_id,price\n"
            "P1,10.0\n"
            "P2,\n"        # empty -> NaN
            "P3,   \n"     # whitespace -> must still count as missing
            "P4,12.0\n"
        )
        df = pd.read_csv(p)
        r = check_column_completeness(df, "price", ColumnRule(), "product_id")
        assert r.count == 2
        assert set(r.offending) == {"P2", "P3"}

    @pytest.mark.parametrize("dtype", ["object", "string"])
    def test_both_string_dtypes_behave_identically(self, dtype):
        s = pd.Series(["a", "", "   ", None], dtype=dtype)
        df = pd.DataFrame({"col": s})
        r = check_column_completeness(df, "col", ColumnRule())
        assert r.count == 3

    def test_numeric_column_is_unaffected(self):
        df = pd.DataFrame({"price": [1.0, None, 3.0]})
        r = check_column_completeness(df, "price", ColumnRule())
        assert r.count == 1


class TestQuarantineSelection:
    def test_only_quarantine_marked_columns_hold_rows_back(self, clean_feed, rules):
        df = clean_feed.copy()
        df["price"] = df["price"].astype(object)
        df["category"] = df["category"].astype(object)
        df.loc[0, "price"] = None      # price: quarantine=True
        df.loc[1, "category"] = None   # category: quarantine=False

        assert quarantine_ids_for(df, rules.completeness, "product_id") == ["P000"]

    def test_rows_are_held_even_when_the_ratio_check_passes(self, clean_feed, rules):
        """A 2%-tolerant rule passes at 2%, but that row still isn't safe."""
        df = clean_feed.copy()
        df["price"] = df["price"].astype(object)
        df.loc[0, "price"] = None

        r = check_column_completeness(
            df, "price", rules.completeness.columns["price"], "product_id"
        )
        assert r.passed  # 1/50 = 2% == the limit
        assert quarantine_ids_for(df, rules.completeness, "product_id") == ["P000"]

    def test_empty_frame_holds_nothing(self, clean_feed, rules):
        assert quarantine_ids_for(clean_feed.iloc[0:0], rules.completeness, "product_id") == []

    def test_falls_back_to_index_without_an_id_column(self, rules):
        df = pd.DataFrame({"price": [1.0, None], "category": ["a", "b"]})
        assert quarantine_ids_for(df, rules.completeness, None) == [1]


class TestPerSourceCompleteness:
    def test_non_unique_index_reports_only_the_blank_row(self):
        """A repeated index label must not pull the valid row into offending."""
        df = pd.DataFrame(
            {"price": [1.0, None, 3.0], "source": ["a", "a", "b"]},
            index=[0, 0, 1],
        )
        rule = PerSourceCompletenessRule(
            column="price", source_column="source", max_null_ratio=0.10, min_source_rows=1
        )
        r = check_per_source_completeness(df, rule)
        assert not r.passed
        assert r.count == 1
        assert r.offending == [0]

    def test_non_unique_index_names_the_blank_row_by_id(self):
        df = pd.DataFrame(
            {
                "product_id": ["P1", "P2", "P3"],
                "price": [1.0, None, 3.0],
                "source": ["a", "a", "b"],
            },
            index=[0, 0, 1],
        )
        rule = PerSourceCompletenessRule(
            column="price", source_column="source", max_null_ratio=0.10, min_source_rows=1
        )
        r = check_per_source_completeness(df, rule, "product_id")
        assert r.offending == ["P2"]

    def test_collapsed_source_fails_though_global_rate_looks_survivable(
        self, multi_source_feed
    ):
        """16% missing feed-wide is one source missing 80% of its own rows."""
        rule = PerSourceCompletenessRule(
            column="price", source_column="source", max_null_ratio=0.10
        )
        r = check_per_source_completeness(multi_source_feed, rule, "product_id")
        assert not r.passed
        assert set(r.details["offending_sources"]) == {"collapsed"}
        assert r.details["offending_sources"]["collapsed"] == {
            "count": 8,
            "total": 10,
            "ratio": 0.8,
        }
        assert r.count == 8
        assert set(r.offending) == {f"C{i:03d}" for i in range(8)}
        assert "collapsed" in r.message

    def test_healthy_feed_passes(self, multi_source_feed):
        rule = PerSourceCompletenessRule(
            column="price", source_column="source", max_null_ratio=0.90
        )
        r = check_per_source_completeness(multi_source_feed, rule, "product_id")
        assert r.passed
        assert r.details["offending_sources"] == {}

    def test_boundary_is_inclusive(self, multi_source_feed):
        at_limit = PerSourceCompletenessRule(
            column="price", source_column="source", max_null_ratio=0.8
        )
        assert check_per_source_completeness(
            multi_source_feed, at_limit, "product_id"
        ).passed

        just_under = PerSourceCompletenessRule(
            column="price", source_column="source", max_null_ratio=0.79
        )
        assert not check_per_source_completeness(
            multi_source_feed, just_under, "product_id"
        ).passed

    def test_min_source_rows_skips_small_cohorts(self):
        """A 2-row source at 100% missing is a small cohort, not a collapse."""
        df = pd.DataFrame(
            {"product_id": ["A", "B"], "price": [None, None], "source": ["tiny", "tiny"]}
        )
        rule = PerSourceCompletenessRule(
            column="price", source_column="source", max_null_ratio=0.0, min_source_rows=5
        )
        r = check_per_source_completeness(df, rule, "product_id")
        assert r.passed

    def test_missing_column_fails_loudly(self, multi_source_feed):
        rule = PerSourceCompletenessRule(column="does_not_exist", source_column="source")
        r = check_per_source_completeness(multi_source_feed, rule, "product_id")
        assert not r.passed
        assert r.details["missing_column"] == "does_not_exist"

    def test_missing_source_column_fails_loudly(self, multi_source_feed):
        rule = PerSourceCompletenessRule(column="price", source_column="does_not_exist")
        r = check_per_source_completeness(multi_source_feed, rule, "product_id")
        assert not r.passed
        assert r.details["missing_column"] == "does_not_exist"

    def test_empty_feed_passes(self, multi_source_feed):
        rule = PerSourceCompletenessRule(
            column="price", source_column="source", max_null_ratio=0.0
        )
        r = check_per_source_completeness(
            multi_source_feed.iloc[0:0], rule, "product_id"
        )
        assert r.passed

    def test_falls_back_to_index_without_an_id_column(self):
        df = pd.DataFrame({"price": [None, None, 10.0], "source": ["a", "a", "a"]})
        rule = PerSourceCompletenessRule(
            column="price", source_column="source", max_null_ratio=0.5
        )
        r = check_per_source_completeness(df, rule, None)
        assert not r.passed
        assert set(r.offending) == {0, 1}

    def test_nan_source_value_is_grouped_and_labelled(self):
        df = pd.DataFrame(
            {
                "product_id": ["A", "B", "C"],
                "price": [None, None, 10.0],
                "source": [None, None, None],
            }
        )
        rule = PerSourceCompletenessRule(
            column="price", source_column="source", max_null_ratio=0.5
        )
        r = check_per_source_completeness(df, rule, "product_id")
        assert not r.passed
        assert "<missing>" in r.details["offending_sources"]


class TestStuckValueCluster:
    @staticmethod
    def _rule(**kw) -> StuckValueClusterRule:
        return StuckValueClusterRule(enabled=True, column="price", **kw)

    def test_distinct_prices_pass(self, clean_feed):
        r = check_stuck_value_cluster(clean_feed, self._rule(), "product_id")
        assert r.passed
        assert r.details["clusters"] == {}

    def test_one_price_repeated_across_many_products_fails(self, stuck_price_feed):
        r = check_stuck_value_cluster(stuck_price_feed, self._rule(), "product_id")
        assert not r.passed
        assert r.count == 20
        assert r.total == 50
        assert r.details["clusters"] == {"9.99": {"count": 20, "share": 0.4}}
        assert "9.99" in r.message
        assert r.offending[:2] == ["P000", "P001"]
        assert len(r.offending) == 10  # SAMPLE_LIMIT

    def test_severity_defaults_to_warn(self, stuck_price_feed):
        r = check_stuck_value_cluster(stuck_price_feed, self._rule(), "product_id")
        assert r.severity is Severity.WARN

    def test_share_at_or_under_the_limit_passes(self, stuck_price_feed):
        # 20/50 = 40% exactly: "more than max_share" is strict.
        assert check_stuck_value_cluster(
            stuck_price_feed, self._rule(max_share=0.4), "product_id"
        ).passed

    def test_cluster_below_min_rows_is_not_flagged(self):
        # 3 of 4 rows share a price - 75%, but three rows are not a cluster.
        df = pd.DataFrame({"product_id": list("ABCD"), "price": [5.0, 5.0, 5.0, 7.0]})
        assert check_stuck_value_cluster(df, self._rule(), "product_id").passed
        assert not check_stuck_value_cluster(
            df, self._rule(min_cluster_rows=3), "product_id"
        ).passed

    def test_blanks_are_not_a_cluster(self, clean_feed):
        """Missing values are completeness's job, not a stuck value."""
        df = clean_feed.copy()
        df["price"] = df["price"].astype(object)
        df.loc[:29, "price"] = ""
        df.loc[30:39, "price"] = None
        r = check_stuck_value_cluster(df, self._rule(), "product_id")
        assert r.passed
        assert r.total == 10

    def test_text_values_are_compared_stripped(self):
        df = pd.DataFrame(
            {
                "product_id": [f"P{i}" for i in range(10)],
                "price": ["9.99", " 9.99", "9.99 ", "9.99", " 9.99 "]
                + ["1", "2", "3", "4", "5"],
            }
        )
        r = check_stuck_value_cluster(df, self._rule(), "product_id")
        assert not r.passed
        assert r.details["clusters"] == {"9.99": {"count": 5, "share": 0.5}}

    def test_missing_column_fails_readably(self, clean_feed):
        r = check_stuck_value_cluster(
            clean_feed, StuckValueClusterRule(enabled=True, column="nope"), "product_id"
        )
        assert not r.passed
        assert "'nope'" in r.message
