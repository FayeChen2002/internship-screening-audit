#!/usr/bin/env python3
"""Score saved internship postings and attach their original evidence."""

import argparse
from datetime import date
import json
import os
from pathlib import Path
from urllib.parse import urlparse

from extractor import ApiAccessError, DEFAULT_MODEL, ExtractionResponseError, openai_extract, replay_extract
from power_bi import refresh_power_bi
from screening import screen
from source_context import CONTEXTS


ROOT = Path(__file__).resolve().parent
FIXTURES = ROOT / "fixtures"
DEMO_JOBS = FIXTURES / "jobs-canada-demo.json"
LABELS = {
    "meets_checked_requirements": "Meets checked conditions",
    "needs_review": "Needs review",
    "ineligible": "Hard mismatch",
    "error": "Extraction or validation failed",
}
MARKS = {"pass": "Met", "fail": "Not met", "review": "Review", "info": "Information"}
ADJUSTMENTS = {
    "restored_explicit_term_dates": "Restored explicit term dates from the source",
    "restored_explicit_duration": "Restored the stated duration from the title or posting",
    "replaced_unsupported_term_dates": "Replaced unsupported term dates with source dates",
    "removed_misclassified_graduation_window": "Removed a graduation window inferred from unrelated wording",
    "kept_internship_season_without_dates": "Kept the named season and removed unsupported calendar dates",
}


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def put_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def validate_jobs(jobs):
    seen = set()
    for job in jobs:
        job_id = job["job_id"]
        if not isinstance(job_id, str) or not job_id or job_id in seen:
            raise ValueError(f"Empty or duplicate posting ID: {job_id!r}")
        seen.add(job_id)
        url = urlparse(job["source_url"])
        if url.scheme not in {"https", "http"} or not url.hostname:
            raise ValueError(f"{job_id}: source_url must link to the posting")
        if job["coverage"] not in {"full", "excerpts"}:
            raise ValueError(f"{job_id}: coverage must be full or excerpts")
        if not isinstance(job["lines"], list) or not job["lines"] or any(
            not isinstance(line, str) or not line.strip() for line in job["lines"]
        ):
            raise ValueError(f"{job_id}: supply nonempty source lines")
        if "source_title" in job and (not isinstance(job["source_title"], str) or not job["source_title"].strip()):
            raise ValueError(f"{job_id}: source_title must be nonempty")
        if "employer" in job and (not isinstance(job["employer"], str) or not job["employer"].strip()):
            raise ValueError(f"{job_id}: employer must be nonempty")
        contexts = job.get("line_context", {})
        valid_numbers = {str(number) for number in range(1, len(job["lines"]) + 1)}
        if not isinstance(contexts, dict) or any(
            number not in valid_numbers or context not in CONTEXTS for number, context in contexts.items()
        ):
            raise ValueError(f"{job_id}: line_context must tag valid evidence lines")
    return jobs


def batch_usage(rows):
    totals = {"responses_with_usage": 0, "input_tokens": 0, "cached_input_tokens": 0,
              "output_tokens": 0, "total_tokens": 0}
    for row in rows:
        usage = row.get("extraction_provenance", {}).get("usage")
        if usage is None:
            continue
        totals["responses_with_usage"] += 1
        for key, count in usage.items():
            totals[key] += count
    return totals


def markdown(report):
    origin = "saved extraction replay" if report["mode"] == "replay" else "OpenAI Responses API"
    text = [
        "# Internship screening report", "",
        f"Screening date {report['as_of']} · {origin}.", "",
    ]
    source_label = "Source posting"
    if report.get("demo_postings"):
        text.extend([
            "This demo ships with composite Canadian postings and a fictional applicant profile. "
            "The posting links open the demo inputs in the project.", "",
        ])
        if report["mode"] == "replay":
            text.extend(["The bundled replay records were authored for this demonstration.", ""])
        source_label = "Demo excerpt"
    if report.get("assume_masters_enrolled"):
        text.extend(["This scenario assumes current master's enrollment.", ""])
    if report["mode"] == "live":
        usage = report["usage"]
        text.extend([
            f"The API reported usage for {usage['responses_with_usage']} responses. "
            f"Total input tokens {usage['input_tokens']:,} (cached {usage['cached_input_tokens']:,}). "
            f"Total output tokens {usage['output_tokens']:,}.", "",
        ])
    text.extend([
        "Outcomes cover the conditions checked in the supplied source text. "
        "The resume recommendation reflects the stated graduation window and the configured profile.",
        "",
        "| Posting | Outcome | Recommended graduation month |", "| --- | --- | --- |"
    ])
    for row in report["jobs"]:
        month = row.get("resume", {}).get("graduation_month") or "Undetermined"
        title = row["title"].replace("|", "\\|")
        text.append(f"| [{title}]({row['source_url']}) | {LABELS[row['eligibility']]} | {month} |")
    for row in report["jobs"]:
        text.extend(["", f"## {row['title']}", "",
                     f"{LABELS[row['eligibility']]} · [{source_label}]({row['source_url']})"])
        if row["eligibility"] == "error":
            text.extend(["", f"- {row['error']}"])
            continue
        text.append("")
        if row.get("source_title") and row["source_title"] != row["title"]:
            text.append(f"- Original title · {row['source_title']}")
        for item in row["checks"]:
            text.append(f"- **{MARKS[item['outcome']]} · {item['label']}**. {item['reason']}")
            for ref in item["evidence"]:
                text.append(f"  - Source L{ref['line']} · {ref['quote']}")
        resume = row["resume"]
        month = resume["graduation_month"] or "Undetermined"
        text.append(f"- **Graduation month · {month}**. "
                    f"{resume.get('note', 'Based on the stated graduation window.')}")
        for ref in resume["evidence"]:
            text.append(f"  - Source L{ref['line']} · {ref['quote']}")
        for note in row["notes"]:
            text.append(f"- {note}")
        for adjustment in row.get("source_adjustments", []):
            text.append(f"- **Source validation** · {ADJUSTMENTS[adjustment['kind']]}")
            for ref in adjustment["evidence"]:
                text.append(f"  - Source L{ref['line']} · {ref['quote']}")
    return "\n".join(text) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--as-of", required=True, help="Screening date, YYYY-MM-DD")
    parser.add_argument("--mode", choices=("live", "replay"), default="live")
    parser.add_argument("--model", default=os.environ.get("OPENAI_MODEL", DEFAULT_MODEL))
    parser.add_argument("--replay", type=Path)
    parser.add_argument("--job", help="Optional single posting ID")
    parser.add_argument("--assume-masters-enrolled", action="store_true",
                        help="Treat an offered Master's program as current for this screening scenario")
    parser.add_argument("--output", type=Path, required=True, help="Directory for the two reports")
    parser.add_argument("--power-bi-project", type=Path,
                        help="Optional folder containing Screening.pbip to update with this batch")
    args = parser.parse_args()
    try:
        date.fromisoformat(args.as_of)
        input_path = args.input or DEMO_JOBS
        demo_postings = input_path.resolve() == DEMO_JOBS
        default_profile = "profile-canada-demo.json" if demo_postings else "profile-example.json"
        default_replay = "extractions-canada-demo.json" if demo_postings else "extractions-contextual.json"
        jobs = validate_jobs(load(input_path))
        if args.job:
            jobs = [job for job in jobs if job["job_id"] == args.job]
        if not jobs:
            raise ValueError("No matching postings")
        profile = load(args.profile or FIXTURES / default_profile)
        if args.mode == "live" and not os.environ.get("OPENAI_API_KEY"):
            raise ValueError("Set OPENAI_API_KEY for live extraction, or use --mode replay")
        stored = load(args.replay or FIXTURES / default_replay) if args.mode == "replay" else {}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"Screening configuration error: {exc}\n")

    rows, records = [], {}
    access_problem = None
    for job in jobs:
        job_id = job["job_id"]
        record = None
        try:
            if access_problem:
                raise ValueError(f"Request not sent after an API access failure: {access_problem}")
            record = (
                replay_extract(job, stored[job_id]) if args.mode == "replay"
                else openai_extract(job, args.model)
            )
            row = screen(job, record, profile, args.as_of,
                         assume_masters_enrolled=args.assume_masters_enrolled)
            records[job_id] = record
        except (OSError, ValueError, KeyError, TypeError) as exc:
            row = {key: job[key] for key in ("job_id", "title", "source_url", "checked_on")}
            if "employer" in job:
                row["employer"] = job["employer"]
            row.update(eligibility="error", error=str(exc))
            if isinstance(exc, ApiAccessError):
                access_problem = str(exc)
            elif isinstance(exc, ExtractionResponseError):
                row["extraction_provenance"] = exc.provenance
            elif record is not None:
                row["extraction_provenance"] = {
                    key: value for key, value in record.items()
                    if key not in {"extraction", "model_extraction", "source_adjustments"}
                }
        rows.append(row)

    args.output.mkdir(parents=True, exist_ok=True)
    report = {"mode": args.mode, "as_of": args.as_of, "jobs": rows,
              "assume_masters_enrolled": args.assume_masters_enrolled}
    if demo_postings:
        report["demo_postings"] = True
    if args.mode == "live":
        report["usage"] = batch_usage(rows)
    put_json(args.output / "screening-results.json", report)
    (args.output / "screening-report.md").write_text(markdown(report), encoding="utf-8")
    if args.mode == "live":
        put_json(args.output / "extractions.json", records)
    errors = sum(row["eligibility"] == "error" for row in rows)
    print(f"{len(rows)} postings screened, {errors} errors · {args.output / 'screening-report.md'}")
    if args.power_bi_project is not None:
        try:
            print(f"Power BI data updated · {refresh_power_bi(report, args.power_bi_project)}")
        except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
            parser.exit(2, f"Screening reports saved, but Power BI refresh failed: {exc}\n")
    return 2 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
