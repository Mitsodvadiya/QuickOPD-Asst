"""Clinician-reviewed history jobs for a PDF selected from the local file source."""
from __future__ import annotations

import hashlib
import json
import secrets
import shutil
import tempfile
import time
from pathlib import Path

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel
from pypdf import PdfReader

from .clinical import parse_clinical_response
from .clinical_v2 import ClinicalResponseError, load_stored_summary
from .gpt_browser import BrowserProcessingError
from .sources import MAX_FILE_BYTES, MAX_FILE_MB


DRIVE_CACHE = Path(tempfile.gettempdir()) / "quickopd_drive_cache"


class SourceSummaryRequest(BaseModel):
    confirm_external_processing: bool


def register_source_history(app, connection, require_admin, check_origin, source, safe_pdf,
                            extractor, executor, processing_enabled):
    with connection() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS source_summary_jobs (
                id TEXT PRIMARY KEY,
                registration TEXT NOT NULL,
                file_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                pdf_sha256 TEXT NOT NULL,
                page_count INTEGER NOT NULL,
                status TEXT NOT NULL,
                summary_json TEXT,
                error_message TEXT,
                created_by INTEGER NOT NULL REFERENCES admins(id),
                reviewed_by INTEGER REFERENCES admins(id),
                created_at INTEGER NOT NULL,
                reviewed_at INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_source_summary_file
                ON source_summary_jobs(registration, file_id, created_at);
        """)

    def recover_interrupted_jobs():
        # The single-process executor cannot resume jobs left by a stopped server.
        # Run at server startup, not at module import (which tests also perform).
        with connection() as conn:
            conn.execute("""UPDATE source_summary_jobs
                SET status='failed', error_message='Processing was interrupted when the server stopped; retry this PDF'
                WHERE status IN ('queued','processing','validating')""")

    app.router.add_event_handler("startup", recover_interrupted_jobs)

    def drive_copy(match) -> Path | None:
        """Drive PDFs are downloaded once to a temporary folder (original file name kept, because the
        ChatGPT attachment is identified by it) and re-used until the Drive file changes."""
        safe_name = Path(match.name).name
        if not safe_name.lower().endswith(".pdf"):
            return None
        stamp = hashlib.sha256(f"{match.id}|{match.modified}".encode()).hexdigest()[:20]
        folder = DRIVE_CACHE / stamp
        target = folder / safe_name
        if not target.is_file():
            try:
                data = source.read(match)
            except Exception:
                raise HTTPException(502, "Could not download the PDF from Google Drive")
            if not data.startswith(b"%PDF-"):
                return None
            for old in DRIVE_CACHE.glob("*"):          # keep only the newest copies
                if old.is_dir() and time.time() - old.stat().st_mtime > 6 * 3600:
                    shutil.rmtree(old, ignore_errors=True)
            folder.mkdir(parents=True, exist_ok=True)
            tmp = folder / (safe_name + ".part")
            tmp.write_bytes(data)
            tmp.replace(target)
        return target

    def selected_pdf(registration: str, file_id: str) -> tuple[Path, str]:
        match = next((file for file in source.find(registration) if file.id == file_id), None)
        if not match:
            raise HTTPException(404, "PDF not found for this registration number")
        path = safe_pdf(match.name) if source.kind == "local" else drive_copy(match)
        if not path:
            raise HTTPException(404, "Selected PDF is missing or invalid")
        if path.stat().st_size > MAX_FILE_BYTES:
            raise HTTPException(413, f"Selected PDF exceeds {MAX_FILE_MB} MB")
        return path, match.name

    def digest(path: Path) -> str:
        value = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                value.update(block)
        return value.hexdigest()

    def process(job_id: str, registration: str, path: Path, expected_hash: str, page_count: int):
        try:
            with connection() as conn:
                conn.execute("UPDATE source_summary_jobs SET status='processing' WHERE id=?", (job_id,))
            if digest(path) != expected_hash:
                raise ValueError("PDF changed before processing")
            raw = extractor(path, registration, page_count)
            with connection() as conn:
                conn.execute("UPDATE source_summary_jobs SET status='validating' WHERE id=?", (job_id,))
            summary = parse_clinical_response(raw, registration, page_count, [path.name])
            if digest(path) != expected_hash:
                raise ValueError("PDF changed during processing")
            with connection() as conn:
                status = "identity_conflict" if summary.get("identity", {}).get("status") == "conflict" else "needs_review"
                conn.execute("UPDATE source_summary_jobs SET status=?,summary_json=? WHERE id=?",
                             (status, json.dumps(summary, ensure_ascii=False), job_id))
        except Exception as exc:
            error = (str(exc)[:220] if isinstance(exc, ClinicalResponseError)
                     else str(exc)[:220] if isinstance(exc, ValueError)
                     else str(exc) if isinstance(exc, BrowserProcessingError)
                     else f"GPT processing failed ({type(exc).__name__}); inspect the local worker and retry")
            with connection() as conn:
                conn.execute("UPDATE source_summary_jobs SET status='failed',error_message=? WHERE id=?",
                             (error, job_id))

    @app.post("/api/source/files/{file_id}/summary-jobs", status_code=202)
    def create_job(file_id: str, registration: str, payload: SourceSummaryRequest, request: Request,
                   admin=Depends(require_admin)):
        check_origin(request)
        if not processing_enabled:
            raise HTTPException(503, "GPT processing disabled; set GPT_PROCESSING_ENABLED=true and connect Chrome")
        if payload.confirm_external_processing is not True:
            raise HTTPException(422, "Explicit confirmation of authorized external processing is required")
        path, filename = selected_pdf(registration, file_id)
        with connection() as conn:
            indexed = conn.execute("SELECT status,verified_registration,checksum FROM indexed_documents "
                                   "WHERE filename=?", (filename,)).fetchone()
        if indexed and indexed["checksum"] == digest(path):
            if indexed["status"] == "conflict" or (indexed["verified_registration"] and
                    indexed["verified_registration"] != registration):
                raise HTTPException(409, "Indexed PDF identity conflicts with this registration")
        try:
            page_count = len(PdfReader(str(path), strict=False).pages)
        except Exception:
            raise HTTPException(422, "Unable to read PDF pages")
        if not 1 <= page_count <= 300:
            raise HTTPException(422, "PDF must contain 1 to 300 pages")
        expected_hash = digest(path)
        with connection() as conn:
            active = conn.execute("SELECT id FROM source_summary_jobs WHERE registration=? AND file_id=? "
                                  "AND status IN ('queued','processing','validating')", (registration, file_id)).fetchone()
            if active:
                raise HTTPException(409, "A summary job is already processing for this PDF")
            job_id = secrets.token_hex(16)
            conn.execute("""INSERT INTO source_summary_jobs
                (id,registration,file_id,filename,pdf_sha256,page_count,status,created_by,created_at)
                VALUES (?,?,?,?,?,?,'queued',?,?)""",
                (job_id, registration, file_id, filename, expected_hash, page_count, admin["id"], int(time.time())))
        executor.submit(process, job_id, registration, path, expected_hash, page_count)
        return {"id": job_id, "status": "queued"}

    @app.get("/api/source/files/{file_id}/summary")
    def latest_summary(file_id: str, registration: str, admin=Depends(require_admin)):
        path, filename = selected_pdf(registration, file_id)
        with connection() as conn:
            row = conn.execute("SELECT * FROM source_summary_jobs WHERE registration=? AND file_id=? "
                               "ORDER BY created_at DESC,rowid DESC LIMIT 1", (registration, file_id)).fetchone()
        if not row:
            return {"status": "not_started", "summary": None, "filename": filename,
                    "processing_enabled": processing_enabled}
        stale = digest(path) != row["pdf_sha256"]
        normalized = (load_stored_summary(row["summary_json"], registration,
                                          filename, row["page_count"])
                      if row["summary_json"] and not stale else None)
        return {"id": row["id"], "status": "stale" if stale else row["status"], "filename": filename,
                "processing_enabled": processing_enabled,
                "summary": normalized,
                "error": row["error_message"], "reviewed_at": row["reviewed_at"]}

    @app.get("/api/source/files/{file_id}/summary-versions")
    def summary_versions(file_id: str, registration: str, admin=Depends(require_admin)):
        path, filename = selected_pdf(registration, file_id)
        current_hash = digest(path)
        with connection() as conn:
            rows = conn.execute("SELECT id,status,summary_json,pdf_sha256,page_count,created_at,reviewed_at "
                                "FROM source_summary_jobs WHERE registration=? AND file_id=? "
                                "ORDER BY created_at DESC,rowid DESC LIMIT 50",
                                (registration, file_id)).fetchall()
        return {"versions": [{"id": row["id"], "status": "stale" if row["pdf_sha256"] != current_hash
                              else row["status"], "schema_version":
                              (load_stored_summary(row["summary_json"], registration,
                                                   filename, row["page_count"]).get("schema_version") or "legacy")
                              if row["summary_json"] else None, "created_at": row["created_at"],
                              "reviewed_at": row["reviewed_at"]} for row in rows]}

    @app.get("/api/source/files/{file_id}/summary-versions/{job_id}")
    def summary_version(file_id: str, job_id: str, registration: str, admin=Depends(require_admin)):
        path, filename = selected_pdf(registration, file_id)
        with connection() as conn:
            row = conn.execute("SELECT * FROM source_summary_jobs WHERE registration=? AND file_id=? AND id=?",
                               (registration, file_id, job_id)).fetchone()
        if not row:
            raise HTTPException(404, "Summary version not found")
        stale = digest(path) != row["pdf_sha256"]
        return {"id": job_id, "status": "stale" if stale else row["status"],
                "summary": (load_stored_summary(row["summary_json"], registration,
                                                filename, row["page_count"])
                            if row["summary_json"] and not stale else None),
                "created_at": row["created_at"], "reviewed_at": row["reviewed_at"]}

    @app.post("/api/source/files/{file_id}/summary/{job_id}/approve")
    def approve(file_id: str, job_id: str, registration: str, request: Request, admin=Depends(require_admin)):
        check_origin(request)
        path, _ = selected_pdf(registration, file_id)
        with connection() as conn:
            row = conn.execute("SELECT status,pdf_sha256,summary_json,page_count FROM source_summary_jobs "
                               "WHERE id=? AND registration=? AND file_id=?",
                               (job_id, registration, file_id)).fetchone()
            if not row:
                raise HTTPException(404, "Summary job not found for this PDF")
            if row["status"] != "needs_review":
                raise HTTPException(409, "Only a pending-review summary may be approved")
            normalized = (load_stored_summary(row["summary_json"], registration, path.name,
                                              row["page_count"]) if row["summary_json"] else {})
            if normalized.get("schema_version") not in ("1.0", "2.0", "legacy-json"):
                raise HTTPException(409, "This history requires regeneration before approval")
            if normalized.get("identity", {}).get("status") == "conflict":
                raise HTTPException(409, "Patient identity conflict requires reconciliation before approval")
            if digest(path) != row["pdf_sha256"]:
                raise HTTPException(409, "Source PDF changed; regenerate summary")
            conn.execute("UPDATE source_summary_jobs SET status='approved',reviewed_by=?,reviewed_at=? WHERE id=?",
                         (admin["id"], int(time.time()), job_id))
        return {"status": "approved"}
