"""Extract normalized, source-linked facts using the OpenAI Responses API."""

import hashlib
import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from source_context import line_context, reconcile_dates, source_line
from vendor.select_resume import bound, merge_windows


PROMPT_VERSION = "extract-v4"
PROMPT = Path(__file__).resolve().parent / "prompts" / f"{PROMPT_VERSION}.md"
ENDPOINT = "https://api.openai.com/v1/responses"
DEFAULT_MODEL = "gpt-4.1-mini"
KINDS = [
    "postsecondary_current", "masters_current", "graduate_current", "graduate_current_or_recent",
    "enrolled_or_recent", "return_to_studies", "return_to_studies_or_required_work_term",
    "term_dates", "term_months", "work_authorization_required", "sponsorship_unavailable",
    "programmatic_ai_prompts", "other_hard_requirement", "supporting_material",
]


class ExtractionResponseError(ValueError):
    """The API returned a response, but its content cannot be screened."""

    def __init__(self, message, provenance):
        super().__init__(message)
        self.provenance = provenance


class ApiAccessError(ValueError):
    """Further requests with the same configuration would be rejected."""


def object_schema(properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


LINES = {"type": "array", "items": {"type": "integer"}}
DATE = {"anyOf": [
    {"type": "string", "pattern": r"^[0-9]{4}-[0-9]{2}(-[0-9]{2})?$"},
    {"type": "null"},
]}
WINDOW = object_schema({"min": DATE, "max": DATE})
SCHEMA = object_schema({
    "graduation": object_schema({
        "status": {"type": "string", "enum": ["known", "not_stated", "unclear"]},
        "windows": {"type": "array", "items": WINDOW},
        "evidence_lines": LINES,
    }),
    "requirements": {"type": "array", "items": object_schema({
        "kind": {"type": "string", "enum": KINDS},
        "label": {"type": "string"},
        "evidence_lines": LINES,
        "start": DATE,
        "end": DATE,
        "months": {"type": ["integer", "null"]},
    })},
})


def source_hash(job):
    content = {key: job[key] for key in ("job_id", "title", "country", "source_url", "lines")}
    content.update({key: job[key] for key in ("source_title", "line_context") if key in job})
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def prompt_hash():
    return hashlib.sha256(PROMPT.read_bytes()).hexdigest()


def evidence(job, lines):
    if not isinstance(lines, list) or not lines:
        raise ValueError("Each extracted requirement must cite at least one source line")
    first = 0 if "source_title" in job else 1
    if any(type(line) is not int or not first <= line <= len(job["lines"]) for line in lines):
        raise ValueError(f"Out of range source line reference: {lines!r}")
    references = []
    for line in sorted(set(lines)):
        item = {"line": line, "quote": source_line(job, line), "source_url": job["source_url"]}
        context = line_context(job, line)
        if context:
            item["context"] = context
        references.append(item)
    return references


def validate(job, extraction):
    if not isinstance(extraction, dict) or set(extraction) != set(SCHEMA["properties"]):
        raise ValueError("Expected a graduation object and requirements array")
    graduation = extraction["graduation"]
    status = graduation["status"]
    if status not in {"known", "not_stated", "unclear"}:
        raise ValueError(f"Unexpected graduation status: {status!r}")
    windows = graduation["windows"]
    if not isinstance(windows, list) or (status == "known") != bool(windows):
        raise ValueError("Only known graduation windows may provide bounds")
    if status == "known":
        merge_windows(windows)
    if status != "not_stated":
        evidence(job, graduation["evidence_lines"])
    elif graduation["evidence_lines"] != []:
        raise ValueError("An absent graduation window cannot cite a positive requirement")

    requirements = extraction["requirements"]
    if not isinstance(requirements, list):
        raise ValueError("Requirements must be an array")
    for requirement in requirements:
        kind = requirement["kind"]
        if kind not in KINDS or not isinstance(requirement["label"], str) or not requirement["label"].strip():
            raise ValueError(f"Invalid requirement: {kind!r}")
        evidence(job, requirement["evidence_lines"])
        for field in ("start", "end"):
            value = requirement[field]
            if value is not None:
                if kind != "term_dates":
                    raise ValueError(f"{kind} cannot supply {field}")
                bound(value)
        start, end = requirement["start"], requirement["end"]
        if start is not None and end is not None and bound(start) > bound(end, upper=True):
            raise ValueError("Term end precedes the start")
        months = requirement["months"]
        if months is not None and (
            kind not in {"term_months", "enrolled_or_recent", "graduate_current_or_recent"}
            or type(months) is not int or months < 1
        ):
            raise ValueError(f"Invalid month count for {kind}: {months!r}")
        if kind == "term_months" and months is None:
            raise ValueError("An explicit duration needs a month count")
    return extraction


def response_usage(result):
    usage = result.get("usage")
    if not isinstance(usage, dict):
        return None
    input_tokens, output_tokens = usage.get("input_tokens"), usage.get("output_tokens")
    if any(type(value) is not int or value < 0 for value in (input_tokens, output_tokens)):
        return None
    input_details = usage.get("input_tokens_details")
    if not isinstance(input_details, dict):
        input_details = {}
    cached_tokens = input_details.get("cached_tokens", 0)
    if type(cached_tokens) is not int or not 0 <= cached_tokens <= input_tokens:
        cached_tokens = 0
    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }


def check_source(job, model_extraction):
    if not isinstance(model_extraction, dict) or set(model_extraction) != set(SCHEMA["properties"]):
        raise ValueError("Expected a graduation object and requirements array")
    refs = model_extraction["graduation"]["evidence_lines"]
    if refs != []:
        evidence(job, refs)
    for item in model_extraction["requirements"]:
        evidence(job, item["evidence_lines"])
    checked, adjustments = reconcile_dates(job, model_extraction)
    return validate(job, checked), adjustments


def openai_extract(job, model, *, transport=urlopen):
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise ValueError("Set OPENAI_API_KEY in the environment for live extraction")
    numbered_lines = [f"0 [job_title]: {job['source_title']}"] if "source_title" in job else []
    for index, line in enumerate(job["lines"], 1):
        context = line_context(job, index)
        description = f" [{context}]" if context else ""
        numbered_lines.append(f"{index}{description}: {line}")
    source = {"title": job.get("source_title", job["title"]), "country": job["country"],
              "numbered_lines": numbered_lines}
    payload = {
        "model": model,
        "store": False,
        "temperature": 0,
        "instructions": PROMPT.read_text(encoding="utf-8"),
        "input": json.dumps(source, ensure_ascii=False),
        "text": {"format": {
            "type": "json_schema", "name": "internship_requirements",
            "strict": True, "schema": SCHEMA,
        }},
    }
    request = Request(
        ENDPOINT, data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    try:
        with transport(request, timeout=60) as response:
            result = json.load(response)
    except HTTPError as exc:
        try:
            code = json.load(exc).get("error", {}).get("code")
        except (ValueError, AttributeError, TypeError):
            code = None
        blocking_codes = {"invalid_api_key", "account_deactivated", "access_terminated",
                          "missing_scope", "insufficient_quota", "credit_balance_exhausted"}
        recognized = isinstance(code, str) and code in blocking_codes
        message = f"Model API returned HTTP {exc.code}" + (f" ({code})" if recognized else "")
        if exc.code in {401, 403} or recognized:
            raise ApiAccessError(message) from exc
        raise ValueError(message) from exc
    except (URLError, TimeoutError) as exc:
        raise ValueError("Could not reach the model API") from exc
    provenance = {
        "source_hash": source_hash(job),
        "origin": "openai_api",
        "model": result.get("model") or model,
        "response_id": result.get("id"),
        "prompt_version": PROMPT_VERSION,
        "prompt_hash": prompt_hash(),
        "schema_hash": hashlib.sha256(json.dumps(SCHEMA, sort_keys=True).encode()).hexdigest(),
        "usage": response_usage(result),
    }
    try:
        if result.get("status") != "completed":
            raise ValueError(f"Model response did not complete: {result.get('status')!r}")
        parts = [
            part for item in result.get("output", []) if item.get("type") == "message"
            for part in item.get("content", [])
        ]
        if any(part["type"] == "refusal" for part in parts):
            raise ValueError("Model refused to extract the posting")
        answer = "".join(part["text"] for part in parts if part["type"] == "output_text")
        model_extraction = json.loads(answer)
        extraction, adjustments = check_source(job, model_extraction)
    except (ValueError, KeyError, TypeError) as exc:
        raise ExtractionResponseError(str(exc), provenance) from exc
    return {**provenance, "extraction": extraction, "model_extraction": model_extraction,
            "source_adjustments": adjustments}


def replay_extract(job, recorded):
    if recorded["source_hash"] != source_hash(job):
        raise ValueError("Replay no longer matches the job description")
    validate(job, recorded["extraction"])
    return recorded
