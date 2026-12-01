import base64
from collections import Counter
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from power_bi import MODEL, PROJECT, audit_records, posting_records, refresh_power_bi


class PowerBiTests(unittest.TestCase):
    def setUp(self):
        self.report = json.loads((PROJECT / "sample-screening-results.json").read_text(encoding="utf-8"))

    def test_sample_jobs_and_source_evidence(self):
        postings = list(posting_records(self.report))
        self.assertEqual(len({row["Job ID"] for row in postings}), 18)
        self.assertEqual({row["Employer"] for row in postings}, {
            "Cloud Platform A", "Regional Bank B", "Industrial Operations C", "Software Studio D",
            "Public Research Lab E", "Commerce Platform F", "Analytics Consultancy G", "Insurance Group H",
        })
        self.assertEqual(Counter(row["Screening status"] for row in postings), {
            "Meets checked conditions": 8, "Needs review": 6, "Hard mismatch": 4,
        })
        by_id = {row["Job ID"]: row for row in postings}
        self.assertEqual(by_id["ca-02"]["Recommended graduation"], "2028-04")
        self.assertIsNone(by_id["ca-06"]["Recommended graduation"])
        audit = list(audit_records(self.report))
        self.assertEqual(len({row["Entry ID"] for row in audit}), 87)
        self.assertEqual({row["Job ID"] for row in audit}, set(by_id))
        role_audit = [row for row in audit if row["Job ID"] == "ca-09"]
        correction = next(row for row in role_audit if row["Requirement"] == "Restored explicit term dates")
        self.assertEqual(correction["Source lines"], "L2, L3")
        self.assertIn("August 20, 2027", correction["JD excerpt"])
        self.assertTrue(any(row["Outcome"] == "Review" and "prompt-driven" in row["JD excerpt"]
                            for row in role_audit if row["JD excerpt"]))
        self.assertTrue(any(row["Job ID"] == "ca-14" and row["Entry type"] == "Screening note"
                            and "conflicts" in row["Decision note"] for row in audit))

    def test_offline_demo_matches_committed_reports(self):
        root = PROJECT.parent
        with TemporaryDirectory() as directory:
            output = Path(directory)
            subprocess.run([
                sys.executable, str(root / "screen.py"), "--mode", "replay",
                "--as-of", "2026-12-01", "--output", str(output),
            ], cwd=root, check=True, capture_output=True, text=True)
            self.assertEqual(json.loads((output / "screening-results.json").read_text(encoding="utf-8")),
                             self.report)
            markdown = (output / "screening-report.md").read_bytes()
            self.assertEqual(markdown, (root / "docs" / "sample-report.md").read_bytes())
            self.assertEqual(markdown, (root / "sample-report.md").read_bytes())

    def test_model_refresh_embeds_rows_without_changing_report(self):
        with TemporaryDirectory() as directory:
            project = Path(directory) / "power-bi"
            shutil.copytree(PROJECT, project)
            before = {file: file.read_bytes() for file in project.rglob("*")
                      if file.is_file() and file != project / MODEL}
            output = refresh_power_bi(self.report, project)
            self.assertEqual(output, project / MODEL)
            self.assertEqual(output.read_bytes(), (PROJECT / MODEL).read_bytes())
            self.assertEqual({file: file.read_bytes() for file in before}, before)
            model = json.loads(output.read_text(encoding="utf-8"))["model"]
            for table, expected in zip(model["tables"], (posting_records(self.report), audit_records(self.report))):
                expression = table["partitions"][0]["source"]["expression"]
                payload = "".join(match[1] for line in expression
                                  if (match := re.fullmatch(r'\s+"([\w+/=]+)",?', line)))
                data = json.loads(base64.b64decode(payload))
                fields = [column["sourceColumn"] for column in table["columns"]]
                self.assertEqual(data, [[row[field] for field in fields] for row in expected])

    def test_extraction_error_retains_the_posting_and_omits_raw_diagnostic(self):
        report = {"jobs": [{
            "job_id": "error-1", "title": "Failed posting", "eligibility": "error",
            "source_url": "https://example.com/posting", "checked_on": "2026-11-30",
            "error": "provider diagnostic", "extraction_provenance": {"response_id": "provider ID"},
        }]}
        posting, = posting_records(report)
        entry, = audit_records(report)
        self.assertEqual(posting["Screening status"], "Extraction error")
        self.assertIsNone(posting["Recommended graduation"])
        self.assertEqual(entry["Job ID"], posting["Job ID"])
        self.assertEqual(entry["Outcome"], "Error")
        self.assertNotIn("provider", json.dumps((posting, entry)))


if __name__ == "__main__":
    unittest.main()
