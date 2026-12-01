"""Apply the applicant's rules to extracted facts without an LLM."""

from datetime import date

from extractor import evidence, validate
from vendor.select_resume import bound, resume_priority, select_resume


def month_number(value):
    year, month = map(int, value[:7].split("-"))
    return year * 12 + month


def degree_end(entry, month):
    if entry.get("expected_end_month"):
        return entry["expected_end_month"]
    if entry.get("end_month") == "Use JD-selected resume":
        return month
    return entry.get("end_month")


def is_graduate(entry):
    degree = entry["degree"].lower()
    return any(word in degree for word in ("master", "mba", "doctor", "phd"))

def is_masters(entry):
    degree = entry["degree"].lower()
    return "master" in degree or "mba" in degree


def enrollment(entries, when, selected_month):
    uncertain = False
    for entry in entries:
        start, end = entry.get("start_month"), degree_end(entry, selected_month)
        if start and bound(start) > bound(when, upper=True):
            continue
        if end and bound(end, upper=True) < bound(when):
            continue
        if start and end and bound(start, upper=True) <= bound(when) and bound(end) >= bound(when, upper=True):
            return "pass"
        uncertain = True
    return "review" if uncertain else "fail"


def recently_graduated(entries, when, term_start, recent_months, selected_month):
    ambiguous = False
    for entry in entries:
        # An expected end is not evidence that a degree was completed.
        completion = entry.get("completed_on")
        latest_possible = degree_end(entry, selected_month)
        if not completion:
            if latest_possible and bound(latest_possible) <= bound(when, upper=True):
                ambiguous = True
            continue
        if bound(completion, upper=True) > bound(when):
            ambiguous = True
            continue
        if recent_months is None or term_start is None:
            ambiguous = True
            continue
        gap = month_number(term_start) - month_number(completion)
        if 0 <= gap < recent_months:
            return "pass"
        if gap == recent_months:
            ambiguous = True
    return "review" if ambiguous else "fail"


def graduation_check(job, extraction, profile):
    status = extraction["status"]
    references = evidence(job, extraction["evidence_lines"]) if extraction["evidence_lines"] else []
    if status == "not_stated":
        reviewed = job.get("source_review", {}).get("graduation_window") == "not_stated"
        status = "unrestricted" if job["coverage"] == "full" or reviewed else "unclear"
    result = select_resume({
        "job_id": job["job_id"],
        "source_url": job["source_url"],
        "checked_on": job["checked_on"],
        "status": status,
        "windows": extraction["windows"],
        "excerpt": " / ".join(item["quote"] for item in references) or (
            "No explicit graduation window in the reviewed JD."
            if status == "unrestricted" else "Available excerpts cannot establish the graduation window."
        ),
    }, profile)
    # A missing file still leaves the date preference from the original selector.
    month = result.get("graduation_month")
    if result["status"] == "missing_resume":
        month = profile["resumes"][result["variant"]]["graduation_month"]
    details = {
        "status": result["status"],
        "variant": result.get("variant"),
        "graduation_month": month,
        "file_verified": result["status"] == "selected",
        "window_status": status,
        "windows": result["normalized_windows"],
        "candidates": result["candidates"],
        "evidence": references,
    }
    if status == "unrestricted":
        details["note"] = "The reviewed posting has no explicit graduation window. The recommendation follows the configured resume priority."
    elif status == "unclear":
        details["note"] = "The available source text does not establish the graduation window."
    elif result["status"] == "ineligible":
        details["note"] = result["reason"] + "."
    return details


def check_requirement(req, job, profile, as_of, selected_month, term_start, term_end,
                      assume_masters_enrolled):
    kind = req["kind"]
    entries = profile["education"]
    availability = profile["availability"]
    if kind in {"postsecondary_current", "masters_current", "graduate_current",
                "graduate_current_or_recent", "enrolled_or_recent"}:
        if kind == "masters_current":
            entries = [entry for entry in entries if is_masters(entry)]
        elif kind.startswith("graduate"):
            entries = [entry for entry in entries if is_graduate(entry)]
        status = enrollment(entries, as_of, selected_month)
        assumed = (status != "pass" and assume_masters_enrolled
                   and any(is_masters(entry) for entry in entries))
        if assumed:
            status = "pass"
        if kind.endswith("or_recent") and status != "pass":
            recent = recently_graduated(entries, as_of, term_start, req["months"], selected_month)
            status = "pass" if recent == "pass" else "review" if "review" in (recent, status) else "fail"
        note = {"pass": "The profile supports the required enrollment or recent graduation status.",
                "review": "The profile dates or completion status are insufficient to verify enrollment.",
                "fail": "The profile does not meet the required enrollment or recent graduation status on the screening date."}[status]
        if assumed:
            note = "This screening scenario assumes current master's enrollment."
    elif kind in {"return_to_studies", "return_to_studies_or_required_work_term"}:
        if term_end is None:
            status, note = "review", "The internship end month is needed to check return to studies."
        elif any(
            end and month_number(end) > month_number(term_end)
            for end in (degree_end(entry, selected_month) for entry in entries)
        ):
            status, note = "pass", "The profile lists a degree program expected to continue after the internship."
        elif kind.endswith("required_work_term") and profile.get("screening", {}).get("mandatory_work_term") is True:
            status, note = "pass", "The profile confirms a mandatory work term."
        else:
            status, note = "review", "The profile does not verify a return to studies or an applicable mandatory work term."
    elif kind == "term_dates":
        start, end = req["start"], req["end"]
        issues = []
        if start and bound(start) < bound(availability["earliest_start"]):
            issues.append(f"Starts before the earliest available month ({availability['earliest_start']}).")
        if end and bound(end, upper=True) > bound(availability["latest_end"], upper=True):
            issues.append(f"Ends after the latest available month ({availability['latest_end']}).")
        if start and end and month_number(end) - month_number(start) + 1 > availability["maximum_months"]:
            issues.append(f"Exceeds the {availability['maximum_months']}-month availability limit.")
        if issues:
            status, note = "fail", " ".join(issues)
        elif start and end:
            status, note = "pass", f"{start} through {end} falls within the availability window."
        else:
            status, note = "review", "The source lacks a complete, verifiable date range."
    elif kind == "term_months":
        months = req["months"]
        status = "pass" if months <= availability["maximum_months"] else "fail"
        note = f"The posting states {months} months. The profile allows up to {availability['maximum_months']} months."
    elif kind in {"work_authorization_required", "sponsorship_unavailable"}:
        country = profile.get("work_authorization", {}).get(job["country"], {})
        field = "authorized_user_answer" if kind == "work_authorization_required" else "employer_sponsorship_required"
        answer = country.get(field)
        if answer is None:
            status, note = "review", "The profile lacks the relevant work authorization or sponsorship answer for this country."
        else:
            favorable = kind == "work_authorization_required"
            status = "pass" if answer is favorable else "fail"
            note = f"Checked against the profile's confirmed answer for {job['country']}."
    elif kind == "programmatic_ai_prompts":
        known = profile.get("screening", {}).get("programmatic_ai_prompts")
        status = "pass" if known is True else "fail" if known is False else "review"
        note = {"pass": "The profile confirms experience integrating AI prompts into code.",
                "fail": "The profile confirms the required prompt automation experience is absent.",
                "review": "The profile has not confirmed experience integrating AI prompts into code."}[status]
    else:
        status = "info" if kind == "supporting_material" else "review"
        note = "Application material." if status == "info" else "This hard condition needs a manual check."
    return {**req, "outcome": status, "reason": note, "evidence": evidence(job, req["evidence_lines"])}


def screen(job, record, profile, as_of, *, assume_masters_enrolled=False):
    date.fromisoformat(as_of)
    extracted = validate(job, record["extraction"])
    resume = graduation_check(job, extracted["graduation"], profile)
    # A representative month lets us check independent study conditions even
    # when the application needs a separate decision on the graduation window.
    fallback = resume_priority(profile)[0]
    month = resume["graduation_month"] or profile["resumes"][fallback]["graduation_month"]
    terms = [req for req in extracted["requirements"] if req["kind"] == "term_dates"]
    starts = [req["start"] for req in terms if req["start"]]
    ends = [req["end"] for req in terms if req["end"]]
    term_start = min(starts, key=bound) if starts else None
    term_end = max(ends, key=lambda value: bound(value, upper=True)) if ends else None
    checks = [
        check_requirement(req, job, profile, as_of, month, term_start, term_end, assume_masters_enrolled)
        for req in extracted["requirements"]
    ]
    notes = []
    complete = [req for req in terms if req["start"] and req["end"]]
    if not complete:
        notes.append("The available text did not establish a complete internship date range.")
    durations = {check["months"] for check in checks if check["kind"] == "term_months"}
    durations.update(month_number(req["end"]) - month_number(req["start"]) + 1 for req in complete)
    if len(durations) > 1:
        notes.append("The stated duration conflicts with the calendar range. Both source excerpts are retained.")
    outcomes = {check["outcome"] for check in checks}
    if "fail" in outcomes or resume["status"] == "ineligible":
        outcome = "ineligible"
    elif "review" in outcomes or notes or resume["status"] == "needs_clarification":
        outcome = "needs_review"
    else:
        outcome = "meets_checked_requirements"
    return {
        **{key: job[key] for key in ("job_id", "title", "source_url", "checked_on", "coverage")},
        **({"employer": job["employer"]} if "employer" in job else {}),
        "source_title": job.get("source_title", job["title"]),
        "as_of": as_of,
        "eligibility": outcome,
        "resume": resume,
        "checks": checks,
        "notes": notes,
        "source_adjustments": [
            {"kind": item["kind"], "evidence": evidence(job, item["evidence_lines"])}
            for item in record.get("source_adjustments", [])
        ],
        "extraction_provenance": {
            key: value for key, value in record.items()
            if key not in {"extraction", "model_extraction", "source_adjustments"}
        },
    }
