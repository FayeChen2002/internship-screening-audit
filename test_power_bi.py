import base64
from collections import Counter
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
import unittest

from power_bi import MODEL, PROJECT, audit_records, posting_records, refresh_power_bi


class PowerBiTests(unittest.TestCase):
    def setUp(self):
        self.report = json.loads((PROJECT / "sample-screening-results.json").read_text(encoding="utf-8"))

    def test_sample_jobs_and_source_evidence(self):
        postings = list(posting_records(self.report))
        self.assertEqual(len({row["Job ID"] for row in postings}), 11)
        self.assertEqual({row["Employer"] for row in postings}, {
            "Aster Works", "Cedar Systems", "Harbor Research", "Juniper Studio", "Northline Labs",
        })
        self.assertEqual(Counter(row["Screening status"] for row in postings), {
            "Meets checked conditions": 6, "Needs review": 2, "Hard mismatch": 3,
        })
        audit = list(audit_records(self.report))
        self.assertEqual(len({row["Entry ID"] for row in audit}), 60)
        self.assertLessEqual({row["Job ID"] for row in audit}, {row["Job ID"] for row in postings})
        role_audit = [row for row in audit if row["Job ID"] == "demo-06"]
        correction = next(row for row in role_audit if row["Requirement"] == "Restored explicit term dates")
        self.assertEqual(correction["Source lines"], "L2, L3")
        self.assertIn("August 13, 2031", correction["JD excerpt"])
        self.assertTrue(any(row["Outcome"] == "Review" and "programmatically" in row["JD excerpt"]
                            for row in role_audit if row["JD excerpt"]))

    def test_model_refresh_embeds_rows_without_changing_report(self):
        with TemporaryDirectory() as directory:
            project = Path(directory) / "power-bi"
            shutil.copytree(PROJECT, project)
            before = {file: file.read_bytes() for file in project.rglob("*")
                      if file.is_file() and file != project / MODEL}
            output = refresh_power_bi(self.report, project)
            self.assertEqual(output, project / MODEL)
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
