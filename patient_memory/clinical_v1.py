"""The clinician's v1 prompt and its patient-bound JSON contract."""
from __future__ import annotations

from copy import deepcopy

from .clinical_v2 import ClinicalResponseError


CLINICAL_V1_PROMPT = """Act as a clinical documentation assistant for a practicing doctor who will read your output in under 30 seconds at the start of an OPD consultation.

SCOPE - read selectively, do NOT summarise the whole file:
1. Scan the PDF only to locate the follow-up / OPD prescriptions and their dates.
2. Take the LATEST 2 to 3 follow-up prescriptions (by clinical date, newest first). Use 3 only if the third adds useful context.
3. For each of those visits, find ONLY the reports that belong to it: investigations, imaging, endoscopy or pathology that were ordered, reviewed or referred to in that visit, or dated within about 2 weeks before it.
4. Ignore all older history, older visits and unrelated reports. At most one short sentence of older background (original diagnosis) may go into clinical_snapshot.

For each included visit capture: date, complaints/status, findings, assessment, the full prescription (drug, dose, frequency, route, duration), changes compared with the previous included visit, advice/follow-up date, and the linked reports with their key values and units.

Keep it brief and scannable. Short phrases, no repetition. Hard limits: clinical_snapshot max 3 sentences; clinical_timeline max 3 events (one per included visit); doctor_attention max 5 items ranked by priority (critical, high, moderate, low), each with a one-line issue and one-line action; each findings list max 5 short items.

Preserve exact dates, values, units, drug names, doses and source page references. Distinguish the latest documented prescription from confirmed current use. Flag illegible entries, conflicting identities, missing information and uncertain findings. Never invent information or recommend undocumented treatment. Clearly separate documented facts from AI interpretation.

Return only valid JSON with this structure (leave anything not documented as null or an empty array):

{
  "schema_version": "1.0",
  "patient": {"name": "", "age": null, "sex": "", "registration_number": "", "consultant": ""},
  "scope": {"followups_included": [{"date": "YYYY-MM-DD", "prescription_pages": [1], "linked_reports": [{"name": "", "date": "YYYY-MM-DD", "source_pages": [1]}]}],
            "older_history_excluded": true},
  "clinical_snapshot": "",
  "diagnoses": [{"name": "", "status": "", "source_pages": [1]}],
  "latest_status": {"date": "YYYY-MM-DD", "symptoms": [], "documented_negatives": [], "clinical_interpretation": "", "source_pages": [1]},
  "clinical_timeline": [{"date": "YYYY-MM-DD", "event": "Follow-up consultation", "findings": [], "management": [], "changes_from_previous": [], "source_pages": [1]}],
  "medications": [{"name": "", "dose": "", "frequency": "", "route": "", "duration": "", "status": "latest documented", "prescribed_date": "YYYY-MM-DD", "change": "new | continued | dose changed | stopped | unchanged", "source_pages": [1]}],
  "investigation_trends": [{"parameter": "", "unit": "", "trend": "improving | worsening | stable", "values": [{"date": "YYYY-MM-DD", "value": 0, "source_pages": [1]}]}],
  "clinical_sections": [],
  "doctor_attention": [{"category": "", "priority": "high", "issue": "", "action": "", "source_pages": [1]}],
  "follow_up": [{"type": "", "plan": "", "status": "", "source_pages": [1]}],
  "uncertainties": [],
  "extraction_status": {"status": "", "requires_manual_review": true, "ready_for_doctor_dashboard": false, "ready_for_database_merge": false}
}

investigation_trends: include a parameter only if it has 2 or more dated numeric values within the included visits/reports.
Include source_pages (arrays) for every clinically significant finding.
When the filename, requested registration, and internal document identity disagree, set patient.identity_verification.status to filename_identity_mismatch, explain both identities, and set safe_to_assign_to_requested_patient to false. Record unrelated patient pages separately. Mark ready_for_doctor_dashboard and ready_for_database_merge false; never combine their findings with the requested patient's chart.

Return JSON only, without Markdown or additional commentary.
"""


def build_v1_prompt(registration: str, page_count: int, file_names: list[str] | None = None) -> str:
    files = ", ".join(file_names or [])
    return (f"Verified application metadata:\nExpected registration number: {registration}\n"
            f"Supplied PDF page count: {page_count}\nSupplied PDF file(s): {files}\n\n"
            + CLINICAL_V1_PROMPT)


_REQUIRED = {
    "patient": dict, "clinical_snapshot": str, "diagnoses": list,
    "latest_status": dict, "clinical_timeline": list, "clinical_sections": list,
    "doctor_attention": list, "follow_up": list, "uncertainties": list,
    "extraction_status": (str, dict),
}
_REG_KEYS = ("registration_number", "registration", "registration_id", "hospital_registration_number")


def validate_v1(obj: dict, registration: str, page_count: int,
                allowed_files: list[str] | None = None) -> dict:
    """Validate the flexible v1 sections without inventing clinical content."""
    if obj.get("schema_version") != "1.0":
        raise ClinicalResponseError("Unsupported clinical schema version")
    for key, kind in _REQUIRED.items():
        if not isinstance(obj.get(key), kind):
            raise ClinicalResponseError(f"Clinical JSON field error: {key}")
    result = deepcopy(obj)
    patient = result["patient"]
    printed_reg = next((str(patient[key]).strip() for key in _REG_KEYS if patient.get(key)), None)
    verification = patient.get("identity_verification")
    if verification is not None and not isinstance(verification, dict):
        raise ClinicalResponseError("Clinical JSON field error: patient.identity_verification")
    verification = verification or {}
    extraction = result["extraction_status"] if isinstance(result["extraction_status"], dict) else {}
    explicit_conflict = (patient.get("identity_conflict") is True or patient.get("identity_status") == "conflict"
        or verification.get("status") in ("filename_identity_mismatch", "conflict")
        or verification.get("filename_matches_document") is False
        or verification.get("safe_to_assign_to_requested_patient") is False
        or extraction.get("identity_verified_for_requested_patient") is False
        or extraction.get("identity_verification_status") in ("failed_filename_match", "conflict")
        or extraction.get("multiple_patient_records_detected") is True)
    conflict = explicit_conflict or bool(printed_reg and printed_reg != registration)
    status = "conflict" if conflict else "unverified"
    result["identity"] = {"registration_number": registration, "status": status,
                          "conflict_details": "Patient identity in the response conflicts with the requested registration" if conflict else None}

    only_file = allowed_files[0] if allowed_files and len(allowed_files) == 1 else None
    citation_count = 0

    def walk(value, in_source=False):
        nonlocal citation_count
        if isinstance(value, list):
            for item in value:
                walk(item, in_source)
        elif isinstance(value, dict):
            if "source_page" not in value:
                for alias in ("pdf_page", "page_number"):
                    if alias in value:
                        value["source_page"] = value[alias]
                        break
                if "source_page" not in value and "page" in value and in_source:
                    value["source_page"] = value["page"]
            if "source_page" in value and "source_file" not in value:
                value["source_file"] = value.get("filename") or value.get("file") or only_file
            if "source_pages" in value:
                pages = value["source_pages"]
                if not isinstance(pages, list) or any(
                    isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= page_count
                    for page in pages
                ):
                    raise ClinicalResponseError("Clinical JSON source_pages contains a page outside the uploaded PDF")
                source_file = value.get("source_file") or only_file
                if allowed_files and source_file not in allowed_files:
                    raise ClinicalResponseError("Clinical JSON cites a document outside the selected source")
                if source_file:
                    value["source_file"] = source_file
                citation_count += len(pages)
            if "source_page" in value and "source_excerpt" not in value and "excerpt" in value:
                value["source_excerpt"] = value["excerpt"]
            if "source_page" in value:
                page = value["source_page"]
                if isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= page_count:
                    raise ClinicalResponseError("Clinical JSON source_page is outside the uploaded PDF")
                source_file = value.get("source_file") or only_file
                if allowed_files and source_file not in allowed_files:
                    raise ClinicalResponseError("Clinical JSON cites a document outside the selected source")
                if source_file:
                    value["source_file"] = source_file
                citation_count += 1
            for key, item in value.items():
                walk(item, key == "source")

    walk(result)
    if not citation_count and not conflict:
        raise ClinicalResponseError("Clinical JSON contains no source_page references")
    return result
