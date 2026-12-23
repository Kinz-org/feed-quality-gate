"""`fqg` - run the gate from a shell, a CI step, or an Airflow BashOperator.

The important behaviour is the exit code: `fqg check` exits non-zero when a
FAIL-severity check fails, so it can be dropped in front of a sync job without
any glue code.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import typer

from . import report as report_mod
from .draft import draft_rules, render_yaml
from .gate import gate
from .rules import RulesError, load_rules

app = typer.Typer(
    add_completion=False,
    help="Quality-and-freshness gate for tabular product/price feeds.",
)


class FeedReadError(Exception):
    """The feed file could not be opened or parsed - a setup problem, not bad data."""


def _read_feed(path: Path, id_column: str | None = None) -> pd.DataFrame:
    """Load a feed by extension. CSV and Parquet cover every current producer.

    For CSV the configured ``id_column`` is read as text: ids are labels, not
    numbers, and type inference turns ``007`` into ``7`` in the JSON report's
    ``quarantined_ids`` and in every check message, so a consumer matching
    them against the feed misses the row. Other columns keep their inferred
    types (a price must still be numeric for the checks).
    """
    suffix = path.suffix.lower()
    if suffix in {".csv", ".txt"}:
        return pd.read_csv(path, dtype={id_column: str} if id_column else None)
    if suffix in {".parquet", ".pq"}:
        return pd.read_parquet(path)
    if suffix in {".json", ".jsonl"}:
        return pd.read_json(path, lines=suffix == ".jsonl")
    raise FeedReadError(f"unsupported feed format: {path.suffix or '(none)'}")


def _rows_as_written(path: Path, part: pd.DataFrame) -> pd.DataFrame:
    """Return the rows of ``part`` exactly as the CSV feed spelled them.

    The checks need pandas' type inference (a price column must be numeric),
    but writing the inferred frame back out is a transformation: ``007``
    becomes ``7``, an EAN loses its leading zero, ``9.90`` becomes ``9.9`` and
    a literal ``NA`` becomes an empty field. A consumer joining ``--clean``
    back on ``product_id`` would silently miss every padded id. So for CSV
    the split rows are re-read as plain text and selected by position.
    ``read_csv`` gives the frame a RangeIndex, so ``part``'s index labels are
    the row positions in the file. Other formats carry their own types and
    are returned unchanged.
    """
    if path.suffix.lower() not in {".csv", ".txt"}:
        return part
    verbatim = pd.read_csv(path, dtype=str, keep_default_na=False)
    return verbatim.iloc[part.index.to_numpy()]


def _load_feed_or_exit(path: Path, id_column: str | None = None) -> pd.DataFrame:
    """Read the feed, or print one line and exit 2 if it cannot be read at all.

    Exit 1 means "the data failed a fail-severity check". A wrong path, a
    directory, a permission problem or an unparseable file is a usage error,
    like a bad rules file, so it gets exit 2 and no traceback.
    """
    try:
        return _read_feed(path, id_column)
    except FeedReadError as exc:
        message = f"{path}: {exc}"
    except FileNotFoundError:
        message = f"{path}: feed file not found"
    except IsADirectoryError:
        message = f"{path}: is a directory, not a feed file"
    except PermissionError:
        message = f"{path}: permission denied"
    except ValueError as exc:
        # One clause for every "the bytes are not a feed" error: pandas'
        # ParserError and EmptyDataError (a zero-byte CSV), the ValueError
        # read_json raises on bad JSON, pyarrow's ArrowInvalid on a file that
        # is not Parquet, and UnicodeDecodeError. All subclass ValueError.
        message = f"{path}: could not parse feed: {exc}"
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(2)


@app.command()
def check(
    input: Path = typer.Option(..., "--input", "-i", help="Feed file (csv/parquet/json)."),
    rules: Path = typer.Option(..., "--rules", "-r", help="Rules YAML file."),
    report: Path | None = typer.Option(None, "--report", help="Write the JSON report here."),
    clean: Path | None = typer.Option(None, "--clean", help="Write passing rows here (CSV)."),
    quarantine: Path | None = typer.Option(None, "--quarantine", help="Held-back rows (CSV)."),
    html: Path | None = typer.Option(None, "--html", help="Write a self-contained HTML report."),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Suppress the console summary."),
) -> None:
    """Evaluate a feed and exit non-zero if it fails the gate."""
    try:
        ruleset = load_rules(rules)
    except RulesError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(2) from exc

    df = _load_feed_or_exit(input, ruleset.id_column)
    result, clean_df, quarantined_df = gate(df, ruleset)

    if report:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(report_mod.to_json(result), encoding="utf-8")
    if clean:
        clean.parent.mkdir(parents=True, exist_ok=True)
        _rows_as_written(input, clean_df).to_csv(clean, index=False)
    if quarantine:
        quarantine.parent.mkdir(parents=True, exist_ok=True)
        _rows_as_written(input, quarantined_df).to_csv(quarantine, index=False)
    if html:
        html.parent.mkdir(parents=True, exist_ok=True)
        html.write_text(report_mod.to_html(result), encoding="utf-8")

    if not quiet:
        typer.echo(report_mod.to_console(result))

    raise typer.Exit(report_mod.exit_code(result))


@app.command()
def explain(
    rules: Path = typer.Option(..., "--rules", "-r", help="Rules YAML file."),
) -> None:
    """Print the active rule set as the gate actually understands it."""
    try:
        ruleset = load_rules(rules)
    except RulesError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(2) from exc

    typer.echo(ruleset.model_dump_json(indent=2))


@app.command()
def init(
    input: Path = typer.Option(..., "--input", "-i", help="Sample feed (csv/parquet/json)."),
    output: Path | None = typer.Option(
        None, "--output", "-o", help="Write the rules here instead of printing them."
    ),
    feed_id: str | None = typer.Option(
        None, "--feed-id", help="feed_id to write. Defaults to the input file's name."
    ),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing --output file."),
) -> None:
    """Draft a rules file from a sample of the feed, for a human to review."""
    if output and output.exists() and not force:
        typer.secho(
            f"{output} already exists - pass --force to overwrite it",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(2)

    sample = _load_feed_or_exit(input)
    if sample.empty:
        # Every guess below is read off the rows. With none, each column would
        # be drafted as "missing on 0.0% of rows" and made strict, a rules
        # file that looks evidence-based and is not. Refuse, like a bad path.
        typer.secho(
            f"{input}: the sample has no rows - draft rules from a sample with data",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(2)

    draft = draft_rules(sample, feed_id=feed_id or input.stem)
    text = render_yaml(draft, source=input.name)

    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
        typer.echo(f"wrote {output} - review it, then run: fqg check -i {input} -r {output}")
    else:
        typer.echo(text, nl=False)


def main() -> None:  # pragma: no cover - thin console-script wrapper
    app()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(app())
