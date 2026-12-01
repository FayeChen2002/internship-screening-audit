import copy
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from extractor import ApiAccessError, ENDPOINT, ExtractionResponseError, check_source, openai_extract, replay_extract
from screen import batch_usage
from screening import screen
from source_context import explicit_terms, term_range


ROOT = Path(__file__).resolve().parent
AS_OF = "2030-11-30"


def fixture(name):
    return json.loads((ROOT / "fixtures" / f"{name}.json").read_text(encoding="utf-8"))


class ScreeningTests(unittest.TestCase):
    def setUp(self):
        self.jobs = {job["job_id"]: job for job in fixture("jobs")}
        self.records = fixture("extractions")
        self.profile = fixture("profile-example")

    def assess(self, job_id):
        job = self.jobs[job_id]
        return screen(job, replay_extract(job, self.records[job_id]), self.profile, AS_OF)

    def test_all_eleven_postings_and_exact_evidence(self):
        expected = {
            "demo-01": "meets_checked_requirements", "demo-02": "needs_review",
            "demo-03": "meets_checked_requirements", "demo-04": "meets_checked_requirements",
            "demo-05": "meets_checked_requirements", "demo-06": "needs_review",
            "demo-07": "meets_checked_requirements", "demo-08": "ineligible",
            "demo-09": "ineligible", "demo-10": "ineligible", "demo-11": "meets_checked_requirements",
        }
        self.assertEqual(set(expected), set(self.jobs))
        for job_id, outcome in expected.items():
            with self.subTest(job_id=job_id):
                row = self.assess(job_id)
                self.assertEqual(row["eligibility"], outcome)
                self.assertEqual(row["resume"]["graduation_month"], "2032-12")
                for check in [*row["checks"], row["resume"]]:
                    for ref in check["evidence"]:
                        self.assertEqual(ref["quote"], self.jobs[job_id]["lines"][ref["line"] - 1])
                        self.assertEqual(ref["source_url"], row["source_url"])

    def test_masters_requirement_is_independent_of_a_valid_graduation_window(self):
        row = self.assess("demo-09")
        self.assertEqual(row["checks"][0]["outcome"], "fail")
        self.assertEqual(row["resume"]["candidates"][0]["eligibility"], "eligible")
        self.profile["education"].append({
            "degree": "PhD", "start_month": "2029-09", "expected_end_month": "2033-01",
        })
        self.assertEqual(self.assess("demo-09")["checks"][0]["outcome"], "fail")

    def test_conflicting_term_statements_block(self):
        row = self.assess("demo-10")
        terms = [check for check in row["checks"] if check["kind"].startswith("term_")]
        self.assertEqual([item["outcome"] for item in terms], ["fail", "fail"])
        self.assertEqual([item["evidence"][0]["line"] for item in terms], [1, 2])
        self.assertTrue(any("conflicts" in note for note in row["notes"]))

    def test_unconfirmed_audit_skill_needs_review(self):
        self.assertEqual(self.assess("demo-06")["eligibility"], "needs_review")
        self.profile["screening"]["programmatic_ai_prompts"] = True
        self.assertEqual(self.assess("demo-06")["eligibility"], "meets_checked_requirements")

    def test_window_prefers_may_when_december_cannot_fit(self):
        job = copy.deepcopy(self.jobs["demo-09"])
        record = copy.deepcopy(self.records["demo-09"])
        job["lines"][0] = "Expected graduation between December 2031 and June 2032."
        record["extraction"]["graduation"]["windows"] = [{"min": "2031-12", "max": "2032-06"}]
        row = screen(job, record, self.profile, AS_OF)
        self.assertEqual(row["resume"]["graduation_month"], "2032-05")
        job["lines"][0] = "Expected graduation by May 15, 2032."
        record["extraction"]["graduation"]["windows"] = [{"min": None, "max": "2032-05-15"}]
        row = screen(job, record, self.profile, AS_OF)
        self.assertEqual(row["resume"]["status"], "needs_clarification")

    def test_partial_source_cannot_confirm_absence(self):
        job = copy.deepcopy(self.jobs["demo-03"])
        job.pop("source_review")
        row = screen(job, self.records[job["job_id"]], self.profile, AS_OF)
        self.assertEqual(row["resume"]["window_status"], "unclear")
        self.assertEqual(row["eligibility"], "needs_review")

    def test_unauthorized_country_uses_profile_facts(self):
        job = copy.deepcopy(self.jobs["demo-03"])
        job["country"] = "USA"
        job["lines"].append("Must be authorized to work in the United States without sponsorship.")
        record = copy.deepcopy(self.records[job["job_id"]])
        for kind in ("work_authorization_required", "sponsorship_unavailable"):
            record["extraction"]["requirements"].append({
                "kind": kind, "label": kind, "evidence_lines": [3],
                "start": None, "end": None, "months": None,
            })
        row = screen(job, record, self.profile, AS_OF)
        self.assertEqual([item["outcome"] for item in row["checks"][-2:]], ["fail", "fail"])

    def test_evidence_refs_and_modified_replay_are_rejected(self):
        job = self.jobs["demo-10"]
        record = self.records["demo-10"]
        record["extraction"]["requirements"][0]["evidence_lines"] = [999]
        with self.assertRaisesRegex(ValueError, "Out of range"):
            replay_extract(job, record)
        job["lines"][0] = "Duration: 4 months."
        with self.assertRaisesRegex(ValueError, "no longer matches"):
            replay_extract(job, record)

    def test_contextual_regression_with_original_model_failure_modes(self):
        contextual = {job["job_id"]: job for job in fixture("jobs-contextual")}
        expected = {
            **dict.fromkeys(("demo-01", "demo-03", "demo-04", "demo-05",
                             "demo-07", "demo-09", "demo-11"), "meets_checked_requirements"),
            **dict.fromkeys(("demo-02", "demo-06", "demo-08"), "needs_review"),
            "demo-10": "ineligible",
        }
        self.assertEqual(set(contextual), set(self.jobs))
        for job_id, job in contextual.items():
            with self.subTest(job_id=job_id):
                raw = copy.deepcopy(self.records[job_id]["extraction"])
                if job_id in {"demo-01", "demo-06"}:
                    raw["requirements"] = [c for c in raw["requirements"] if c["kind"] != "term_dates"]
                if job_id == "demo-02":
                    raw["graduation"] = {"status": "unclear", "windows": [], "evidence_lines": [1]}
                    raw["requirements"][0].update(start="2031-06", end="2031-08")
                checked, adjustments = check_source(job, raw)
                row = screen(job, {"extraction": checked, "source_adjustments": adjustments},
                             self.profile, AS_OF, assume_masters_enrolled=True)
                self.assertEqual(row["eligibility"], expected[job_id])
                self.assertEqual(row["resume"]["graduation_month"], "2032-12")
                terms = [(term["start"], term["end"]) for term in row["checks"] if term["kind"] == "term_dates"]
                if job_id == "demo-01":
                    self.assertEqual(terms, [("2031-05", "2031-08")])
                    self.assertIn("restored_explicit_term_dates", [a["kind"] for a in adjustments])
                elif job_id == "demo-02":
                    self.assertEqual(terms, [(None, None)])
                    self.assertEqual(row["resume"]["window_status"], "unrestricted")
                    self.assertIn("removed_misclassified_graduation_window", [a["kind"] for a in adjustments])
                elif job_id == "demo-06":
                    self.assertEqual(terms, [("2031-05-03", "2031-08-13")])
                    checks = {c["kind"]: c["outcome"] for c in row["checks"]}
                    self.assertEqual(checks["programmatic_ai_prompts"], "review")
                    self.assertEqual(checks["term_dates"], "pass")

    def test_context_dates_handle_shared_year_and_split_labels_without_guessing(self):
        self.assertEqual(term_range("May-August 2031"), ("2031-05", "2031-08"))
        self.assertEqual(term_range("2031-05-31 to 2031-05"), ("2031-05-31", "2031-05"))
        self.assertIsNone(term_range("November–February 2031"))
        self.assertIsNone(term_range("June–August 2031 or May–July 2031"))
        job = {"title": "Internship", "lines": [
            "Internship Start Date: May 3, 2031", "End Date: August 13, 2031",
            "Applications close May 1, 2031",
        ]}
        self.assertEqual(explicit_terms(job), {("2031-05-03", "2031-08-13"): {1, 2}})
        job["lines"][1] = "Application deadline: August 13, 2031"
        self.assertFalse(explicit_terms(job))
        job["lines"] = ["Work term dates:", "May 3rd 2031 to August 13th 2031"]
        self.assertEqual(explicit_terms(job), {("2031-05-03", "2031-08-13"): {1, 2}})

    def test_explicit_graduation_in_title_remains_a_graduation_condition(self):
        job = {"title": "Must graduate in Summer 2031", "lines": ["Must graduate in Summer 2031"],
               "line_context": {"1": "job_title"}, "source_url": "https://example.com/job"}
        raw = {"graduation": {"status": "unclear", "windows": [], "evidence_lines": [1]}, "requirements": []}
        checked, adjustments = check_source(job, raw)
        self.assertEqual(checked["graduation"], raw["graduation"])
        self.assertEqual(adjustments, [])

    def test_explicit_term_overrides_wrong_model_normalization(self):
        job = next(job for job in fixture("jobs-contextual") if job["job_id"] == "demo-01")
        raw = copy.deepcopy(self.records[job["job_id"]]["extraction"])
        raw["requirements"][0].update(start="2031-06", end="2031-08", months=4)
        checked, adjustments = check_source(job, raw)
        term = next(item for item in checked["requirements"] if item["kind"] == "term_dates")
        self.assertEqual((term["start"], term["end"], term["months"]), ("2031-05", "2031-08", None))
        self.assertEqual(term["evidence_lines"], [1])
        self.assertTrue(any(a["kind"] == "replaced_unsupported_term_dates" for a in adjustments))

    def test_original_title_is_valid_evidence_without_shifting_body_references(self):
        job = next(job for job in fixture("jobs-contextual") if job["job_id"] == "demo-03")
        raw = copy.deepcopy(self.records[job["job_id"]]["extraction"])
        raw["requirements"].append({"kind": "term_months", "label": "Four months",
                                    "evidence_lines": [0], "start": None, "end": None, "months": 4})
        checked, adjustments = check_source(job, raw)
        row = screen(job, {"extraction": checked, "source_adjustments": adjustments}, self.profile, AS_OF)
        self.assertEqual(row["checks"][-1]["evidence"][0]["quote"], job["source_title"])
        self.assertEqual(row["checks"][0]["evidence"][0]["quote"], job["lines"][0])
        with self.assertRaisesRegex(ValueError, "Out of range"):
            check_source(self.jobs[job["job_id"]], raw)

    def test_api_request_and_response_parsing(self):
        job_id = "demo-09"
        job = next(job for job in fixture("jobs-contextual") if job["job_id"] == job_id)
        extraction = self.records[job_id]["extraction"]

        def fake_transport(request, *, timeout):
            self.assertEqual(request.full_url, ENDPOINT)
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(timeout, 60)
            self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
            payload = json.loads(request.data)
            self.assertEqual(set(payload), {"model", "store", "instructions", "input", "text", "temperature"})
            self.assertFalse(payload["store"])
            self.assertEqual(payload["temperature"], 0)
            self.assertTrue(payload["text"]["format"]["strict"])
            source = json.loads(payload["input"])
            self.assertEqual(source["title"], job["source_title"])
            self.assertEqual(source["numbered_lines"][0], "0 [job_title]: " + job["source_title"])
            self.assertEqual(source["numbered_lines"][1], "1 [graduation]: " + job["lines"][0])
            self.assertNotIn("2032-12", payload["input"])
            return io.BytesIO(json.dumps({
                "id": "resp_test", "status": "completed", "model": "test-model",
                "usage": {"input_tokens": 950, "input_tokens_details": {"cached_tokens": 120},
                          "output_tokens": 210, "total_tokens": 1160},
                "output": [
                    {"type": "reasoning"},
                    {"type": "message", "content": [{"type": "output_text", "text": json.dumps(extraction)}]},
                ],
            }).encode())

        with patch.dict("os.environ", {"OPENAI_API_KEY": "test-token"}):
            record = openai_extract(job, "test-model", transport=fake_transport)
        self.assertEqual(record["response_id"], "resp_test")
        self.assertEqual(record["origin"], "openai_api")
        row = screen(job, record, self.profile, AS_OF)
        self.assertEqual(row["eligibility"], "ineligible")
        self.assertEqual(batch_usage([row]), {
            "responses_with_usage": 1, "input_tokens": 950, "cached_input_tokens": 120,
            "output_tokens": 210, "total_tokens": 1160,
        })

    def test_failed_response_retains_reported_usage(self):
        def fake_transport(request, *, timeout):
            return io.BytesIO(json.dumps({
                "id": "resp_incomplete", "status": "incomplete",
                "usage": {"input_tokens": 100, "output_tokens": 20},
            }).encode())

        with patch.dict("os.environ", {"OPENAI_API_KEY": "test-token"}), self.assertRaises(ExtractionResponseError) as expected:
            openai_extract(self.jobs["demo-09"], "test-model", transport=fake_transport)
        self.assertEqual(expected.exception.provenance["usage"]["total_tokens"], 120)

    def test_auth_failure_retains_error_code_without_server_message(self):
        def fake_transport(request, *, timeout):
            error = {"error": {"code": "invalid_api_key", "message": "key-fragment-not-for-logs"}}
            raise HTTPError(ENDPOINT, 401, "Unauthorized", {}, io.BytesIO(json.dumps(error).encode()))

        with patch.dict("os.environ", {"OPENAI_API_KEY": "test-token"}), self.assertRaises(ApiAccessError) as expected:
            openai_extract(self.jobs["demo-09"], "test-model", transport=fake_transport)
        self.assertEqual(str(expected.exception), "Model API returned HTTP 401 (invalid_api_key)")


if __name__ == "__main__":
    unittest.main()
