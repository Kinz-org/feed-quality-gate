"""Tests for rule loading and the CLI surface."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from feed_quality_gate.cli import app
from feed_quality_gate.rules import RulesError, load_rules

runner = CliRunner()


class TestRuleLoading:
    def test_shipped_example_is_valid(self):
        """rules.example.yaml is documentation - it must actually parse."""
        rules = load_rules("rules.example.yaml")
        assert rules.feed_id == "example-competitor-prices"
        assert rules.timestamp_column == "scraped_at"
        assert rules.completeness.columns["price"].quarantine is True
        assert rules.completeness.columns["category"].quarantine is False

    def test_missing_file_message_names_the_path(self, tmp_path):
        with pytest.raises(RulesError, match="not found"):
            load_rules(tmp_path / "nope.yaml")

    def test_malformed_yaml_is_reported_readably(self, tmp_path):
        p = tmp_path / "bad.yaml"
        p.write_text("feed_id: [unclosed\n")
        with pytest.raises(RulesError, match="not valid YAML"):
            load_rules(p)

    def test_invalid_values_are_reported_by_field(self, tmp_path):
        p = tmp_path / "bad.yaml"
        p.write_text("freshness:\n  max_age_days: -3\n")
        with pytest.raises(RulesError, match="max_age_days"):
            load_rules(p)

    def test_top_level_must_be_a_mapping(self, tmp_path):
        p = tmp_path / "bad.yaml"
        p.write_text("- a\n- b\n")
        with pytest.raises(RulesError, match="mapping"):
            load_rules(p)

    @pytest.mark.parametrize(
        ("body", "key"),
        [
            # top level: the whole freshness block would be dropped
            ("freshnes:\n  max_age_days: 1\n", "freshnes"),
            # inside a block
            ("freshness:\n  max_age_day: 1\n", "freshness.max_age_day"),
            # inside a per-column rule: quarantine would silently stay on
            (
                "completeness:\n  columns:\n    price:\n      quarantine_rows: false\n",
                "completeness.columns.price.quarantine_rows",
            ),
            ("per_source_completeness:\n  source_col: src\n", "per_source_completeness.source_col"),
        ],
    )
    def test_unknown_keys_are_rejected_by_name(self, tmp_path, body, key):
        """A typo must be a config error (exit 2), not a silently applied default."""
        p = tmp_path / "typo.yaml"
        p.write_text(body)
        with pytest.raises(RulesError, match=rf"{re.escape(key)}: unknown key"):
            load_rules(p)

    def test_cli_exits_2_on_a_misspelt_key(self, tmp_path):
        feed = _write_feed(tmp_path, FRESH_ROWS)
        rules = _write_rules(
            tmp_path, "timestamp_column: scraped_at\nfreshnes:\n  max_age_days: 1\n"
        )
        result = runner.invoke(app, ["check", "-i", str(feed), "-r", str(rules)])
        assert result.exit_code == 2, result.output
        assert "freshnes" in result.output

    def test_defaults_apply_to_an_empty_file(self, tmp_path):
        p = tmp_path / "empty.yaml"
        p.write_text("")
        rules = load_rules(p)
        assert rules.feed_id == "unnamed-feed"
        assert rules.freshness.enabled is True


def _write_feed(tmp_path, rows):
    import pandas as pd

    p = tmp_path / "feed.csv"
    pd.DataFrame(rows).to_csv(p, index=False)
    return p


def _write_rules(tmp_path, body):
    p = tmp_path / "rules.yaml"
    p.write_text(body)
    return p


# The CLI evaluates against the real clock, so date these rows an hour ago.
# They used to say 2099-01-01, which only read as fresh because freshness took
# the max over future-dated rows; it now ignores those.
_RECENT = (datetime.now(UTC) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

FRESH_ROWS = [
    {"product_id": "P1", "price": 10.0, "scraped_at": _RECENT},
    {"product_id": "P2", "price": 12.0, "scraped_at": _RECENT},
]

RULES_BODY = """
feed_id: cli-test
id_column: product_id
timestamp_column: scraped_at
freshness:
  max_age_days: 3650000
completeness:
  columns:
    price:
      max_null_ratio: 0.0
      severity: fail
"""


class TestReadFeedFormats:
    """`_read_feed` picks its reader by extension; each branch must round-trip."""

    @pytest.mark.parametrize("suffix, lines", [(".json", False), (".jsonl", True)])
    def test_json_feeds_are_read(self, tmp_path, suffix, lines):
        import pandas as pd

        feed = tmp_path / f"feed{suffix}"
        pd.DataFrame(FRESH_ROWS).to_json(feed, orient="records", lines=lines)
        rules = _write_rules(tmp_path, RULES_BODY)
        res = runner.invoke(app, ["check", "-i", str(feed), "-r", str(rules)])
        assert res.exit_code == 0, res.output
        assert "PASSED" in res.output

    @pytest.mark.parametrize("suffix", [".parquet", ".pq"])
    def test_parquet_feeds_are_read(self, tmp_path, suffix):
        # pyarrow comes in through the [dev] extra, so this runs in CI.
        import pandas as pd

        feed = tmp_path / f"feed{suffix}"
        pd.DataFrame(FRESH_ROWS).to_parquet(feed, index=False)
        rules = _write_rules(tmp_path, RULES_BODY)
        res = runner.invoke(app, ["check", "-i", str(feed), "-r", str(rules)])
        assert res.exit_code == 0, res.output
        assert "PASSED" in res.output

    def test_parquet_feed_values_reach_the_checks(self, tmp_path):
        # A null price must survive the Parquet round-trip and fail the gate,
        # so a reader that drops or coerces values cannot pass unnoticed.
        import pandas as pd

        rows = FRESH_ROWS + [{"product_id": "P3", "price": None, "scraped_at": _RECENT}]
        feed = tmp_path / "feed.parquet"
        pd.DataFrame(rows).to_parquet(feed, index=False)
        rules = _write_rules(tmp_path, RULES_BODY)
        res = runner.invoke(app, ["check", "-i", str(feed), "-r", str(rules)])
        assert res.exit_code == 1, res.output
        assert "FAILED" in res.output

    def test_unsupported_extension_is_rejected(self, tmp_path):
        feed = tmp_path / "feed.xlsx"
        feed.write_text("irrelevant", encoding="utf-8")
        rules = _write_rules(tmp_path, RULES_BODY)
        res = runner.invoke(app, ["check", "-i", str(feed), "-r", str(rules)])
        assert res.exit_code != 0
        assert "unsupported feed format" in res.output


class TestCli:
    def test_passing_feed_exits_zero(self, tmp_path):
        feed = _write_feed(tmp_path, FRESH_ROWS)
        rules = _write_rules(tmp_path, RULES_BODY)
        res = runner.invoke(app, ["check", "-i", str(feed), "-r", str(rules)])
        assert res.exit_code == 0, res.output
        assert "PASSED" in res.output

    def test_failing_feed_exits_nonzero(self, tmp_path):
        rows = FRESH_ROWS + [
            {"product_id": "P3", "price": None, "scraped_at": _RECENT}
        ]
        feed = _write_feed(tmp_path, rows)
        rules = _write_rules(tmp_path, RULES_BODY)
        res = runner.invoke(app, ["check", "-i", str(feed), "-r", str(rules)])
        assert res.exit_code == 1
        assert "FAILED" in res.output

    def test_header_only_feed_fails_with_freshness_off(self, tmp_path):
        """Regression: an empty extract passed the gate (exit 0, 100/100)
        whenever freshness was disabled."""
        feed = tmp_path / "feed.csv"
        feed.write_text("product_id,price,scraped_at\n")
        body = RULES_BODY.replace(
            "freshness:\n  max_age_days: 3650000", "freshness:\n  enabled: false"
        )
        assert "enabled: false" in body
        rules = _write_rules(tmp_path, body)
        res = runner.invoke(app, ["check", "-i", str(feed), "-r", str(rules)])
        assert res.exit_code == 1, res.output
        assert "row_count" in res.output

    def test_writes_report_clean_and_quarantine_files(self, tmp_path):
        rows = FRESH_ROWS + [
            {"product_id": "P3", "price": None, "scraped_at": _RECENT}
        ]
        feed = _write_feed(tmp_path, rows)
        rules = _write_rules(tmp_path, RULES_BODY)
        report_p = tmp_path / "out" / "report.json"
        clean_p = tmp_path / "out" / "clean.csv"
        held_p = tmp_path / "out" / "held.csv"

        res = runner.invoke(
            app,
            [
                "check", "-i", str(feed), "-r", str(rules),
                "--report", str(report_p),
                "--clean", str(clean_p),
                "--quarantine", str(held_p),
                "--quiet",
            ],
        )
        assert res.exit_code == 1
        payload = json.loads(report_p.read_text())
        assert payload["feed_id"] == "cli-test"
        assert payload["quarantined_ids"] == ["P3"]
        assert "P3" not in clean_p.read_text()
        assert "P3" in held_p.read_text()

    def test_clean_and_quarantine_csvs_keep_values_as_written(self, tmp_path):
        """Regression: --clean/--quarantine wrote pandas' inferred types back
        out, so padded ids and EANs lost their leading zeros (007 -> 7)."""
        feed = tmp_path / "feed.csv"
        feed.write_text(
            "product_id,ean,price,note,scraped_at\n"
            f"007,0612345678901,9.90,NA,{_RECENT}\n"
            f"010,0000000000017,,keep,{_RECENT}\n"
            f"011,0612345678918,12.50,,{_RECENT}\n",
            encoding="utf-8",
        )
        rules = _write_rules(tmp_path, RULES_BODY)
        clean_p = tmp_path / "out" / "clean.csv"
        held_p = tmp_path / "out" / "held.csv"

        res = runner.invoke(
            app,
            [
                "check", "-i", str(feed), "-r", str(rules),
                "--clean", str(clean_p),
                "--quarantine", str(held_p),
                "--quiet",
            ],
        )
        # The checks still see a numeric price: the blank one fails the gate.
        assert res.exit_code == 1, res.output
        assert clean_p.read_text(encoding="utf-8").splitlines() == [
            "product_id,ean,price,note,scraped_at",
            f"007,0612345678901,9.90,NA,{_RECENT}",
            f"011,0612345678918,12.50,,{_RECENT}",
        ]
        assert held_p.read_text(encoding="utf-8").splitlines() == [
            "product_id,ean,price,note,scraped_at",
            f"010,0000000000017,,keep,{_RECENT}",
        ]

    def test_json_report_keeps_csv_ids_as_written(self, tmp_path):
        """Regression: the checks read the CSV with type inference, so the
        report's quarantined_ids (and sample ids in messages) said 7 where the
        feed and the quarantine CSV say 007."""
        feed = tmp_path / "feed.csv"
        feed.write_text(
            "product_id,price,scraped_at\n"
            f"007,,{_RECENT}\n"
            f"011,12.50,{_RECENT}\n",
            encoding="utf-8",
        )
        rules = _write_rules(tmp_path, RULES_BODY)
        report_p = tmp_path / "out" / "report.json"

        res = runner.invoke(
            app,
            ["check", "-i", str(feed), "-r", str(rules), "--report", str(report_p), "--quiet"],
        )
        assert res.exit_code == 1, res.output
        payload = json.loads(report_p.read_text(encoding="utf-8"))
        assert payload["quarantined_ids"] == ["007"]
        assert "007" in json.dumps(payload["results"])

    def test_id_column_as_text_keeps_other_columns_typed(self, tmp_path):
        """Only the id column is read as text; price stays numeric, so a
        well-formed feed with numeric-looking ids still passes."""
        feed = tmp_path / "feed.csv"
        feed.write_text(
            "product_id,price,scraped_at\n"
            f"001,9.90,{_RECENT}\n"
            f"002,12.50,{_RECENT}\n",
            encoding="utf-8",
        )
        rules = _write_rules(tmp_path, RULES_BODY)
        res = runner.invoke(app, ["check", "-i", str(feed), "-r", str(rules), "--quiet"])
        assert res.exit_code == 0, res.output

    def test_writes_html_report(self, tmp_path):
        rows = FRESH_ROWS + [
            {"product_id": "P3", "price": None, "scraped_at": _RECENT}
        ]
        feed = _write_feed(tmp_path, rows)
        rules = _write_rules(tmp_path, RULES_BODY)
        html_p = tmp_path / "out" / "report.html"

        res = runner.invoke(
            app,
            [
                "check", "-i", str(feed), "-r", str(rules),
                "--html", str(html_p),
                "--quiet",
            ],
        )
        assert res.exit_code == 1
        content = html_p.read_text()
        assert content.startswith("<!doctype html")
        assert "cli-test" in content

    def test_bad_rules_exit_two_not_one(self, tmp_path):
        """Config error and data failure must be distinguishable by exit code."""
        feed = _write_feed(tmp_path, FRESH_ROWS)
        rules = _write_rules(tmp_path, "freshness:\n  max_age_days: -1\n")
        res = runner.invoke(app, ["check", "-i", str(feed), "-r", str(rules)])
        assert res.exit_code == 2

    def test_unsupported_format_is_rejected(self, tmp_path):
        feed = tmp_path / "feed.xlsx"
        feed.write_text("nope")
        rules = _write_rules(tmp_path, RULES_BODY)
        res = runner.invoke(app, ["check", "-i", str(feed), "-r", str(rules)])
        assert res.exit_code != 0

    def test_missing_feed_exits_two_with_the_path_not_a_traceback(self, tmp_path):
        """A wrong -i path is a usage error (2), not a data failure (1)."""
        missing = tmp_path / "nope.csv"
        rules = _write_rules(tmp_path, RULES_BODY)
        res = runner.invoke(app, ["check", "-i", str(missing), "-r", str(rules)])
        assert res.exit_code == 2, res.output
        assert str(missing) in res.output
        assert "not found" in res.output
        assert "Traceback" not in res.output
        assert not isinstance(res.exception, FileNotFoundError)

    def test_directory_as_feed_exits_two(self, tmp_path):
        folder = tmp_path / "feed.csv"
        folder.mkdir()
        rules = _write_rules(tmp_path, RULES_BODY)
        res = runner.invoke(app, ["check", "-i", str(folder), "-r", str(rules)])
        assert res.exit_code == 2, res.output
        assert str(folder) in res.output

    def test_unsupported_format_exits_two_naming_the_path(self, tmp_path):
        feed = tmp_path / "feed.xlsx"
        feed.write_text("nope")
        rules = _write_rules(tmp_path, RULES_BODY)
        res = runner.invoke(app, ["check", "-i", str(feed), "-r", str(rules)])
        assert res.exit_code == 2, res.output
        assert "unsupported feed format: .xlsx" in res.output
        assert str(feed) in res.output

    @pytest.mark.parametrize(
        ("name", "content"),
        [
            ("empty.csv", b""),
            ("broken.json", b"{not json"),
            ("broken.jsonl", b'{"product_id": 1}\n{not json\n'),
            ("text.parquet", b"this is not a parquet file\n"),
        ],
    )
    @pytest.mark.parametrize("command", ["check", "init"])
    def test_unparseable_feed_exits_two_naming_the_path(self, tmp_path, name, content, command):
        """An empty or corrupt file is a usage error (2), never the data-failed 1."""
        feed = tmp_path / name
        feed.write_bytes(content)
        out = tmp_path / "rules.yaml"
        if command == "check":
            args = ["check", "-i", str(feed), "-r", str(_write_rules(tmp_path, RULES_BODY))]
        else:
            args = ["init", "-i", str(feed), "-o", str(out)]
        res = runner.invoke(app, args)
        assert res.exit_code == 2, res.output
        assert str(feed) in res.output
        assert "could not parse feed" in res.output
        assert "Traceback" not in res.output
        assert not isinstance(res.exception, ValueError)
        if command == "init":
            assert not out.exists()

    def test_init_on_a_missing_sample_exits_two(self, tmp_path):
        missing = tmp_path / "nope.csv"
        out = tmp_path / "rules.yaml"
        res = runner.invoke(app, ["init", "-i", str(missing), "-o", str(out)])
        assert res.exit_code == 2, res.output
        assert str(missing) in res.output
        assert not out.exists()

    def test_explain_emits_the_resolved_rules(self, tmp_path):
        rules = _write_rules(tmp_path, RULES_BODY)
        res = runner.invoke(app, ["explain", "-r", str(rules)])
        assert res.exit_code == 0
        assert json.loads(res.output)["feed_id"] == "cli-test"
