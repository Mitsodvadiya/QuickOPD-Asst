import json
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from pypdf import PdfWriter

from patient_memory.clinical import build_clinical_history_prompt, parse_clinical_json, parse_clinical_response
from patient_memory.main import create_app


def example_summary(reg="213862", page=1):
    return json.dumps({"registration_number": reg, "encounters": [
        {"visit_date": "2026-11-18", "reports": [{"statement": "CBC documented", "source_page": page,
         "source_excerpt": "Complete blood count", "uncertain": False}], "prescriptions": [], "clinical_findings": [], "follow_up": []}],
        "alerts": [], "unresolved_questions": ["Confirm handwritten medicines"]})


class ClinicalProcessingTests(unittest.TestCase):
    def test_validation_rejects_wrong_patient_and_page(self):
        with self.assertRaises(ValueError):
            parse_clinical_json(example_summary("999999"), "213862", 2)
        with self.assertRaises(ValueError):
            parse_clinical_json(example_summary(page=3), "213862", 2)

    def test_clinical_history_prompt_requires_json_and_rejects_new_markdown(self):
        prompt = build_clinical_history_prompt("8058337", 4, ["REG_8058337.pdf"])
        self.assertIn('"schema_version": "1.0"', prompt)
        self.assertNotIn('"schema_version":"2.0"', prompt)
        self.assertIn('LATEST 2 to 3 follow-up prescriptions', prompt)
        self.assertIn("Expected registration number: 8058337", prompt)
        self.assertIn("Supplied PDF file(s): REG_8058337.pdf", prompt)
        with self.assertRaises(ValueError):
            parse_clinical_response("# PATIENT CLINICAL HISTORY\n\n## Quick Clinical Snapshot\nStable.", "8058337", 4)

    def test_v1_patient_identity_and_source_page_validation(self):
        filename = "REG_8058337.pdf"
        obj = {"schema_version": "1.0", "patient": {"registration_number": "8058337"},
               "clinical_snapshot": "Documented history", "diagnoses": [], "latest_status": {},
               "clinical_timeline": [{"finding": "Synthetic finding", "source_page": 2}],
               "clinical_sections": [], "doctor_attention": [], "follow_up": [],
               "uncertainties": [], "extraction_status": "complete"}
        result = parse_clinical_response(json.dumps(obj), "8058337", 4, [filename])
        self.assertEqual(result["schema_version"], "1.0")
        self.assertEqual(result["clinical_timeline"][0]["source_file"], filename)
        self.assertEqual(result["identity"]["status"], "unverified")
        obj["clinical_timeline"][0]["source_page"] = 5
        with self.assertRaises(ValueError):
            parse_clinical_response(json.dumps(obj), "8058337", 4, [filename])
        obj["clinical_timeline"][0]["source_page"] = 2
        obj["clinical_timeline"][0]["source_file"] = "other.pdf"
        with self.assertRaises(ValueError):
            parse_clinical_response(json.dumps(obj), "8058337", 4, [filename])
        obj["clinical_timeline"][0]["source_file"] = filename
        obj["patient"]["registration_number"] = "another-patient"
        self.assertEqual(parse_clinical_response(json.dumps(obj), "8058337", 4, [filename])["identity"]["status"], "conflict")
        obj["patient"]["registration_number"] = "8058337"
        obj["clinical_timeline"][0] = {"finding": "Synthetic finding", "source": {"page": 2}}
        self.assertEqual(parse_clinical_response(json.dumps(obj), "8058337", 4, [filename])
                         ["clinical_timeline"][0]["source"]["source_page"], 2)

    def test_v1_rich_json_keeps_multi_page_sources_and_identity_hold(self):
        filename = "REG_900005_Synthetic.pdf"
        obj = {"schema_version": "1.0",
               "patient": {"name": "Synthetic A", "registration_number": "900006",
                           "identity_verification": {"status": "filename_identity_mismatch",
                               "filename_identity": "Synthetic B, registration 900005",
                               "internal_document_identity": "Synthetic A, registration 900006",
                               "safe_to_assign_to_requested_patient": False, "source_pages": [1]}},
               "clinical_snapshot": "Synthetic history", "diagnoses": [{"name": "Test condition", "source_pages": [1, 2]}],
               "latest_status": {"last_available_cbc": {"date": "2026-01-01", "hemoglobin_g_dl": 7,
                                                         "source_pages": [2]}},
               "clinical_timeline": [], "clinical_sections": [], "doctor_attention": [],
               "follow_up": [], "uncertainties": [],
               "extraction_status": {"status": "completed_with_identity_safety_block",
                   "ready_for_doctor_dashboard": False, "ready_for_database_merge": False,
                   "identity_verified_for_requested_patient": False}}
        result = parse_clinical_response(json.dumps(obj), "900005", 2, [filename])
        self.assertEqual(result["identity"]["status"], "conflict")
        self.assertEqual(result["diagnoses"][0]["source_pages"], [1, 2])
        self.assertEqual(result["diagnoses"][0]["source_file"], filename)
        obj["patient"]["registration_number"] = "900005"
        self.assertEqual(parse_clinical_response(json.dumps(obj), "900005", 2, [filename])
                         ["identity"]["status"], "conflict")
        obj["diagnoses"][0]["source_pages"] = [1, 3]
        with self.assertRaises(ValueError):
            parse_clinical_response(json.dumps(obj), "900005", 2, [filename])

    def test_async_job_requires_consent_then_review(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            pdf_dir = folder / "pdfs"
            pdf_dir.mkdir()
            writer = PdfWriter()
            writer.add_blank_page(width=612, height=792)
            with (pdf_dir / "213862.pdf").open("wb") as file:
                writer.write(file)
            app = create_app(db_path=folder / "test.db", pdf_directory=pdf_dir,
                setup_key="this-is-a-long-local-test-setup-key", extractor=lambda *_: example_summary())
            with TestClient(app) as client:
                headers = {"Origin": "http://testserver"}
                client.post("/api/auth/signup", headers=headers, json={"name": "Doctor", "email": "doctor@example.org",
                    "password": "correct horse battery staple", "setup_key": "this-is-a-long-local-test-setup-key"})
                client.post("/api/auth/login", headers=headers, json={"email": "doctor@example.org", "password": "correct horse battery staple"})
                client.post("/api/patients", headers=headers, json={"registration": "213862"})
                url = "/api/patients/213862/summary-jobs"
                self.assertEqual(client.post(url, headers=headers, json={"confirm_external_processing": False}).status_code, 422)
                started = client.post(url, headers=headers, json={"confirm_external_processing": True})
                self.assertEqual(started.status_code, 202, started.text)
                for _ in range(100):
                    current = client.get("/api/patients/213862/summary").json()
                    if current["status"] not in ("queued", "processing", "validating"):
                        break
                    time.sleep(.02)
                self.assertEqual(current["status"], "needs_review", current)
                self.assertEqual(current["summary"]["schema_version"], "legacy-json")
                self.assertEqual(current["summary"]["events"][0]["investigations"][0]["source"]["source_page"], 1)
                approved = client.post(f"/api/patients/213862/summary/{started.json()['id']}/approve", headers=headers)
                self.assertEqual(approved.status_code, 200)
                self.assertEqual(client.get("/api/patients/213862/summary").json()["status"], "approved")
                writer = PdfWriter()
                writer.add_blank_page(width=612, height=792)
                writer.add_blank_page(width=612, height=792)
                with (pdf_dir / "213862.pdf").open("wb") as file:
                    writer.write(file)
                self.assertEqual(client.get("/api/patients/213862/summary").json()["status"], "stale")


if __name__ == "__main__":
    unittest.main()
