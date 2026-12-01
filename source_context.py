"""Check model output against explicit, context-tagged JD evidence."""

import calendar
from collections import defaultdict
from copy import deepcopy
from datetime import date
import re

from vendor.select_resume import bound


CONTEXTS = {"job_title", "work_term", "graduation", "enrollment", "requirements", "application_deadline"}
TERM_HEADING = re.compile(r"\b(?:(?:internship|work term|co-op term) "
                          r"(?:start date(?: to end date)?|dates?|term)|term)\s*:", re.I)
START_DATE = re.compile(r"^(?:(?:internship|work term|co-op term) )?start date\s*:\s*", re.I)
END_DATE = re.compile(r"^(?:(?:internship|work term|co-op term) )?end date\s*:\s*", re.I)
PLACEMENT = re.compile(r"\b(?:student placement|internship)\s*\(", re.I)
GRAD_DATE = re.compile(r"\b(?:graduation|graduating|expected to graduate|"
                       r"graduate (?:by|in|on|between|before|after)|degree completion)\b", re.I)
SEASON = re.compile(r"\b(?:spring|summer|autumn|fall|winter)\s+[0-9]{4}\b", re.I)
OPTIONS = re.compile(r"\bor\b|\beither\b|\bchoose\b", re.I)
DURATION = re.compile(r"(?<![\d.])\b([1-9][0-9]*)\s*[-–]?\s*months?\b", re.I)
MONTH = "|".join((*calendar.month_name[1:], *calendar.month_abbr[1:], "Sept"))
DATE_PART = (
    rf"(?P<{{p}}month>{MONTH})\b\.?"
    r"(?:\s+(?P<{p}day>[0-9]{{1,2}})(?:st|nd|rd|th)?\b)?"
    r"(?:\s*,?\s*(?P<{p}year>[0-9]{{4}})\b)?"
)
CONNECTOR = r"\s*(?:[-–—]|,?\s*(?:to|through|until|(?:and\s+)?(?:ends|concludes)\s+on))\s*"
WORD_RANGE = re.compile(DATE_PART.format(p="a") + CONNECTOR + DATE_PART.format(p="b"), re.I)
ISO_PART = r"[0-9]{4}-[0-9]{2}(?:-[0-9]{2})?"
ISO_RANGE = re.compile(rf"\b({ISO_PART}){CONNECTOR}({ISO_PART})\b", re.I)
MONTHS = {name.lower()[:3]: i for i, name in enumerate(calendar.month_name) if i}


def term_range(text):
    if OPTIONS.search(text):
        return None
    iso = ISO_RANGE.search(text)
    word = WORD_RANGE.search(text) if not iso else None
    try:
        if iso:
            start, end = iso.groups()
            for value in (start, end):
                date.fromisoformat(value if len(value) == 10 else value + "-01")
        elif word:
            month_a, month_b = [MONTHS[word[p + "month"].lower()[:3]] for p in ("a", "b")]
            year_a, year_b = word["ayear"], word["byear"]
            if not (year_a or year_b) or (not year_a or not year_b) and month_a > month_b:
                return None
            year_a, year_b = int(year_a or year_b), int(year_b or year_a)
            day_a, day_b = word["aday"], word["bday"]
            date(year_a, month_a, int(day_a or 1))
            date(year_b, month_b, int(day_b or 1))
            start = f"{year_a:04}-{month_a:02}" + (f"-{int(day_a):02}" if day_a else "")
            end = f"{year_b:04}-{month_b:02}" + (f"-{int(day_b):02}" if day_b else "")
        else:
            return None
    except ValueError:
        return None
    return (start, end) if bound(start) <= bound(end, upper=True) else None


def source_line(job, number):
    return job["source_title"] if number == 0 else job["lines"][number - 1]


def line_context(job, number):
    if number == 0:
        return "job_title"
    explicit = job.get("line_context", {}).get(str(number))
    if explicit:
        return explicit
    line = source_line(job, number)
    title = job.get("source_title", job["title"]).casefold()
    source = line.strip().casefold()
    if source == title or SEASON.fullmatch(source) and source in title:
        return "job_title"
    if TERM_HEADING.search(line) or PLACEMENT.search(line):
        return "work_term"
    return None


def explicit_terms(job):
    found = defaultdict(set)
    lines = job["lines"]
    for ix, line in enumerate(lines, 1):
        if line_context(job, ix) != "work_term" or GRAD_DATE.search(line):
            continue
        period = term_range(line)
        refs = [ix]
        if not period and ix < len(lines):
            next_line = lines[ix]
            if line_context(job, ix + 1) in {"application_deadline", "graduation", "job_title"} or GRAD_DATE.search(next_line):
                continue
            start_label, end_label = START_DATE.match(line.strip()), END_DATE.match(next_line.strip())
            if start_label and end_label:
                period = term_range(f"{line.strip()[start_label.end():]} to {next_line.strip()[end_label.end():]}")
            elif TERM_HEADING.fullmatch(line.strip()):
                period = term_range(next_line)
            if period:
                refs.append(ix + 1)
        if period:
            found[period].update(refs)
    return found


def explicit_durations(job):
    found = defaultdict(set)
    first = 0 if "source_title" in job else 1
    for number in range(first, len(job["lines"]) + 1):
        if line_context(job, number) not in {"job_title", "work_term"}:
            continue
        line = source_line(job, number)
        if GRAD_DATE.search(line) or OPTIONS.search(line):
            continue
        for value in DURATION.findall(line):
            found[int(value)].add(number)
    return found


def reconcile_dates(job, extraction):
    result = deepcopy(extraction)
    notes = []
    graduation = result["graduation"]
    grad_refs = graduation["evidence_lines"]
    if graduation["status"] in {"known", "unclear"} and grad_refs and all(
        line_context(job, number) in {"job_title", "work_term", "enrollment", "application_deadline"}
        and not GRAD_DATE.search(source_line(job, number))
        for number in grad_refs
    ):
        result["graduation"] = {"status": "not_stated", "windows": [], "evidence_lines": []}
        notes.append({"kind": "removed_misclassified_graduation_window", "evidence_lines": grad_refs})

    expected = explicit_terms(job)
    durations = explicit_durations(job)
    verified = set()
    retained = []
    for requirement in result["requirements"]:
        if requirement["kind"] != "term_dates":
            retained.append(requirement)
            continue
        refs = set(requirement["evidence_lines"])
        period = (requirement["start"], requirement["end"])
        matched = [pair for pair, source in expected.items() if refs & source]
        if matched:
            if period in matched and expected[period] <= refs and requirement["months"] is None:
                retained.append(requirement)
                verified.add(period)
            else:
                notes.append({"kind": "replaced_unsupported_term_dates", "evidence_lines": sorted(refs)})
        elif any(period) and all(
            line_context(job, number) in {"job_title", "work_term"}
            and SEASON.search(source_line(job, number))
            and not term_range(source_line(job, number))
            for number in refs
        ):
            retained.append({**requirement, "start": None, "end": None, "months": None})
            notes.append({"kind": "kept_internship_season_without_dates", "evidence_lines": sorted(refs)})
        else:
            retained.append(requirement)
    for period, refs in expected.items():
        if period not in verified:
            retained.append({"kind": "term_dates", "label": "Internship start and end dates",
                             "start": period[0], "end": period[1], "months": None,
                             "evidence_lines": sorted(refs)})
            notes.append({"kind": "restored_explicit_term_dates", "evidence_lines": sorted(refs)})
    for months, refs in durations.items():
        matching = [
            req for req in retained if req["kind"] == "term_months" and req["months"] == months
        ]
        if matching:
            for req in matching:
                if not set(req["evidence_lines"]) & refs:
                    req["evidence_lines"] = sorted(refs)
        else:
            retained.append({"kind": "term_months", "label": "Stated internship duration",
                             "start": None, "end": None, "months": months, "evidence_lines": sorted(refs)})
            notes.append({"kind": "restored_explicit_duration", "evidence_lines": sorted(refs)})
    result["requirements"] = retained
    return result, notes
