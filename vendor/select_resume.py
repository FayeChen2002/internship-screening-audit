#!/usr/bin/env python3
"""Choose an existing resume from verified, normalized JD graduation windows."""
import argparse
import calendar
from datetime import date
import hashlib
import json
from pathlib import Path
import re


def bound(value, upper=False):
    if value is None:
        return date.max.toordinal() if upper else date.min.toordinal()
    if not isinstance(value, str):
        raise ValueError("Date bounds must be YYYY-MM or YYYY-MM-DD strings")
    if re.fullmatch(r"\d{4}-\d{2}", value):
        year, month = map(int, value.split("-"))
        day = calendar.monthrange(year, month)[1] if upper else 1
        return date(year, month, day).toordinal()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return date.fromisoformat(value).toordinal()
    raise ValueError(f"Invalid date bound: {value!r}")


def merge_windows(windows):
    intervals = []
    for window in windows:
        if not isinstance(window, dict) or set(window) - {"min", "max"}:
            raise ValueError("Window keys must be min and/or max")
        if window.get("min") is None and window.get("max") is None:
            raise ValueError("Use unrestricted for a window without bounds")
        start, end = bound(window.get("min")), bound(window.get("max"), True)
        if start > end:
            raise ValueError("Window minimum is after maximum")
        intervals.append((start, end))
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def resume_priority(profile):
    resumes = profile["resumes"]
    legacy = ["december", "may"]
    priority = profile.get("resume_priority", legacy if set(resumes) == set(legacy) else list(resumes))
    if not isinstance(priority, list) or not priority or len(priority) != len(resumes) or set(priority) != set(resumes):
        raise ValueError("resume_priority must list every configured resume variant exactly once")
    return priority


def select_resume(requirements, profile):
    if not isinstance(requirements, dict):
        raise ValueError("Requirements must be a JSON object")
    for key in ("source_url", "checked_on", "excerpt"):
        if not isinstance(requirements.get(key), str) or not requirements[key].strip():
            raise ValueError(f"Verified evidence field required: {key}")
    if not re.match(r"https?://", requirements["source_url"]):
        raise ValueError("source_url must be the verified JD HTTP(S) URL")
    date.fromisoformat(requirements["checked_on"])
    status = requirements.get("status")
    windows = requirements.get("windows")
    if status not in {"known", "unrestricted", "unclear"}:
        raise ValueError("status must explicitly be known, unrestricted, or unclear")
    if not isinstance(windows, list):
        raise ValueError("windows must be an explicit array")
    if status == "known" and not windows:
        raise ValueError("known requires at least one accepted graduation window")
    if status != "known" and windows:
        raise ValueError("unrestricted/unclear require empty windows")
    result = {
        "job_id": requirements.get("job_id"),
        "evidence": {k: requirements[k] for k in ("source_url", "checked_on", "excerpt")},
        "jd_status": status,
        "normalized_windows": windows,
        "candidates": [],
    }
    if status == "unclear":
        return dict(result, status="needs_clarification", reason="JD graduation wording is unresolved")
    accepted = merge_windows(windows) if status == "known" else [(bound(None), bound(None, True))]
    for variant in resume_priority(profile):
        resume = profile["resumes"][variant]
        month = resume["graduation_month"]
        if not isinstance(month, str) or not re.fullmatch(r"\d{4}-\d{2}", month):
            raise ValueError("Resume graduation_month must have month precision")
        first, last = bound(month), bound(month, True)
        covers = any(start <= first and last <= end for start, end in accepted)
        overlaps = any(start <= last and first <= end for start, end in accepted)
        eligibility = "eligible" if covers else "uncertain" if overlaps else "ineligible"
        result["candidates"].append({"variant": variant, "graduation_month": month, "eligibility": eligibility})
    for candidate in result["candidates"]:
        if candidate["eligibility"] == "uncertain":
            return dict(result, status="needs_clarification", reason=f"{candidate['variant']} graduation month only partially satisfies exact JD dates")
        if candidate["eligibility"] == "eligible":
            variant = candidate["variant"]
            path = Path(profile["resumes"][variant]["path"]).expanduser()
            if not path.is_file():
                return dict(result, status="missing_resume", variant=variant, path=str(path), reason="Do not substitute another variant because the preferred file is missing")
            return dict(result, status="selected", variant=variant, graduation_month=candidate["graduation_month"], path=str(path.resolve()), sha256=hashlib.sha256(path.read_bytes()).hexdigest(), reason="First eligible resume in the configured priority order")
    return dict(result, status="ineligible", reason="No supplied graduation month satisfies the verified posting windows")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requirements", required=True, type=Path)
    parser.add_argument("--profile", type=Path, default=Path(__file__).resolve().parents[1] / "fixtures" / "profile-example.json")
    args = parser.parse_args()
    try:
        requirements = json.loads(args.requirements.read_text(encoding="utf-8"))
        profile = json.loads(args.profile.read_text(encoding="utf-8"))
        result = select_resume(requirements, profile)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"Invalid input: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
