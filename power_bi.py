"""Refresh the Power BI project from a saved screening report."""

import argparse
import base64
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from textwrap import wrap
from urllib.parse import urlparse


PROJECT = Path(__file__).resolve().parent / "power-bi"
MODEL = Path("Screening.SemanticModel/model.bim")
STATUS = {
    "meets_checked_requirements": "Meets checked conditions",
    "needs_review": "Needs review",
    "ineligible": "Hard mismatch",
    "error": "Extraction error",
}
OUTCOME = {"pass": "Met", "fail": "Not met", "review": "Review", "info": "Information"}


def posting_records(report):
    for job in report["jobs"]:
        host = urlparse(job["source_url"]).hostname
        yield {
            "Job ID": job["job_id"],
            "Posting": job["title"],
            "Employer": job.get("employer") or host,
            "Screening status": STATUS[job["eligibility"]],
            "Recommended graduation": job.get("resume", {}).get("graduation_month"),
            "Checked on": job["checked_on"],
            "Posting URL": job["source_url"],
        }


def audit_entries(job):
    for item in job.get("checks", []):
        yield "Requirement", OUTCOME[item["outcome"]], item["label"], item["reason"], item["evidence"]
    for item in job.get("source_adjustments", []):
        yield "Rule adjustment", "Adjusted", item["kind"].replace("_", " ").capitalize(), None, item["evidence"]
    if resume := job.get("resume"):
        outcome = {"known": "Information", "unrestricted": "Information", "unclear": "Review"}
        yield ("Graduation window", outcome[resume["window_status"]], "Graduation window",
               resume.get("note"), resume["evidence"])
    for note in job.get("notes", []):
        yield "Screening note", "Review", "Screening note", note, []
    if job["eligibility"] == "error":
        # The original report holds the diagnostic, which may include provider-supplied text.
        yield "Extraction error", "Error", "Extraction or validation failed", None, []


def audit_records(report):
    for job in report["jobs"]:
        for number, (kind, outcome, label, note, evidence) in enumerate(audit_entries(job), 1):
            yield {
                "Job ID": job["job_id"],
                "Entry ID": f"{job['job_id']}:{number}",
                "Entry type": kind,
                "Outcome": outcome,
                "Requirement": label,
                "Source lines": ", ".join(f"L{ref['line']}" for ref in evidence) or None,
                "JD excerpt": "\n".join(ref["quote"] for ref in evidence) or None,
                "Decision note": note,
            }


def import_expression(columns, records):
    columns = [column for column in columns if "sourceColumn" in column]
    names = [column["sourceColumn"] for column in columns]
    rows = [[record[name] for name in names] for record in records]
    payload = base64.b64encode(json.dumps(rows, ensure_ascii=False).encode("utf-8")).decode("ascii")
    quoted_payload = ",\n".join(f'        "{chunk}"' for chunk in wrap(payload, 120))
    names_m = ", ".join(f'"{name}"' for name in names)
    m_types = {"string": "type text", "dateTime": "type date"}
    types_m = ", ".join(
        f'{{"{column["sourceColumn"]}", {m_types[column["dataType"]]}}}' for column in columns
    )
    return f'''let
    Payload = Text.Combine({{
{quoted_payload}
    }}),
    Rows = Json.Document(Binary.FromText(Payload, BinaryEncoding.Base64)),
    Source = Table.FromRows(Rows, {{{names_m}}}),
    Typed = Table.TransformColumnTypes(Source, {{{types_m}}}, "en-US")
in
    Typed'''.splitlines()


def refresh_power_bi(report, project):
    path = project / MODEL
    model = json.loads(path.read_text(encoding="utf-8-sig"))
    records = {"Postings": posting_records(report), "Audit": audit_records(report)}
    tables = {table["name"]: table for table in model["model"]["tables"]}
    for name, rows in records.items():
        table = tables[name]
        partition = next(item for item in table["partitions"] if item["name"] == name)
        partition["source"]["expression"] = import_expression(table["columns"], rows)

    # Write once after both tables have been built, and replace the file atomically.
    temp_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
            temp_path = Path(temp.name)
            json.dump(model, temp, indent=2, ensure_ascii=False)
            temp.write("\n")
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="Path to screening-results.json")
    parser.add_argument("--project", type=Path, default=PROJECT, help="Folder containing Screening.pbip")
    args = parser.parse_args()
    try:
        report = json.loads(args.report.read_text(encoding="utf-8"))
        print(f"Power BI data updated · {refresh_power_bi(report, args.project)}")
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
        parser.exit(2, f"Power BI refresh failed: {exc}\n")


if __name__ == "__main__":
    main()
