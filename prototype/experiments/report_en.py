"""English report: results/tables_en/ and RESULTS.md from the files in results/.

    python -m experiments.report_en [--results DIR] [--target FILE]

The experiment scripts and experiments.report write their Markdown tables with Korean
labels (results/tables/*.md), and some label columns of the CSV files are Korean too.
labels_en.csv gives the English text of every such label. This script

1. writes results/tables_en/<name>.md: each table of results/tables/ with every cell that
   contains Korean replaced by its English text; all other cells, numbers included, are
   copied unchanged;
2. renders RESULTS.template.en.md with experiments.report.render(), reading the tables
   from tables_en/, and writes the result to RESULTS.md: in the prototype folder when the
   results are in results/, otherwise in the results folder (or to --target).

The results folder is results/, or ZT_RESULTS_DIR when it is set, as for the experiments.
It stops with an error if a Korean cell has no English text in labels_en.csv, and reports
a placeholder that cannot be filled or Korean text left in the output. Run it after
experiments.report, which writes results/tables/ and results/headline.json;
experiments.run_all runs both.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path

from .report import MISSING, render
from .util import PROTOTYPE_DIR, results_dir

HANGUL = re.compile("[" + chr(0xAC00) + "-" + chr(0xD7A3) + "]")  # Hangul syllables
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def load_labels(path: Path) -> dict[str, str]:
    with open(path, encoding="utf-8", newline="") as f:
        labels = {row["korean"]: row["english"] for row in csv.DictReader(f)}
    bad = [k for k, v in labels.items() if HANGUL.search(v)]
    if bad:
        sys.exit(f"labels_en.csv: English text still contains Korean for {len(bad)} entries, e.g. {bad[0]!r}")
    return labels


SEPARATOR = re.compile(r"^\s*\|?\s*:?-{3,}")


def _translate_cell(part: str, labels: dict[str, str], missing: set[str], header: bool = False) -> str:
    text = part.strip()
    if not text or not HANGUL.search(text):
        return part
    if text not in labels:
        missing.add(text)
        return part
    english = labels[text]
    if header and english[:1].islower():
        english = english[0].upper() + english[1:]
    lead = part[: len(part) - len(part.lstrip())]
    trail = part[len(part.rstrip()):]
    return lead + english + trail


def translate_line(line: str, labels: dict[str, str], missing: set[str], header: bool = False) -> str:
    if "|" not in line:
        return _translate_cell(line, labels, missing)
    return "|".join(_translate_cell(part, labels, missing, header) for part in line.split("|"))


def translate_tables(results: Path, labels: dict[str, str]) -> list[str]:
    """Write tables_en/; return notes on lines whose numbers differ after translation."""
    source, target = results / "tables", results / "tables_en"
    target.mkdir(parents=True, exist_ok=True)
    missing: set[str] = set()
    notes = []
    for path in sorted(source.glob("*.md")):
        lines = path.read_text(encoding="utf-8").split("\n")
        headers = {i for i in range(len(lines) - 1) if "|" in lines[i] and SEPARATOR.match(lines[i + 1])}
        english = [translate_line(line, labels, missing, i in headers) for i, line in enumerate(lines)]
        for ko, en in zip(lines, english):
            if sorted(NUMBER.findall(ko)) != sorted(NUMBER.findall(en)):
                notes.append(f"{path.name}: numbers in a label differ after translation: {en[:100]}")
        (target / path.name).write_text("\n".join(english), encoding="utf-8")
    if missing:
        listed = "\n  ".join(sorted(missing)[:20])
        sys.exit(f"labels_en.csv has no English text for {len(missing)} table cells, e.g.\n  {listed}")
    return notes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--results", type=Path, default=None, help="results folder (default: results/ or ZT_RESULTS_DIR)")
    ap.add_argument("--target", type=Path, default=None,
                    help="output file (default: RESULTS.md of the prototype for results/, else RESULTS.md in the results folder)")
    a = ap.parse_args(argv)
    results = a.results or results_dir()

    labels = load_labels(PROTOTYPE_DIR / "labels_en.csv")
    notes = translate_tables(results, labels)

    template = (PROTOTYPE_DIR / "RESULTS.template.en.md").read_text(encoding="utf-8")
    template = template.replace("{{include:tables/", "{{include:tables_en/")
    text = render(template, results)
    # values that placeholders read straight from Korean label columns
    for korean in sorted(labels, key=len, reverse=True):
        if korean in text:
            text = text.replace(korean, labels[korean])

    problems = []
    if MISSING in text:
        problems.append(f"{text.count(MISSING)} placeholder(s) could not be filled")
        text = text.replace(MISSING, "(no result: the experiment was not run)")
    left = sorted(set(HANGUL.findall(text)))
    if left:
        problems.append(f"Korean characters left in the report: {''.join(left[:20])}")

    if a.target:
        target = a.target
    elif results.resolve() == (PROTOTYPE_DIR / "results").resolve():
        target = PROTOTYPE_DIR / "RESULTS.md"
    else:
        target = results / "RESULTS.md"
    target.write_text(text, encoding="utf-8")
    print(f"tables written: {results / 'tables_en'}")
    print(f"report written: {target}")
    for note in notes:
        print("note:", note)
    for problem in problems:
        print("problem:", problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
