"""Offline-first admin authentication, patient registry and protected PDF retrieval."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Cookie, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field
from pypdf import PdfReader

from .clinical import parse_clinical_response
from .clinical_v2 import ClinicalResponseError, load_stored_summary
from .gpt_browser import chrome_status, extract_with_browser
from .indexing import inspect_pdf
from .inbox import MetaMessenger, SimulatedMessenger, register_inbox
from .source_history import register_source_history
from .sources import DriveSource, LocalSource

ROOT = Path(__file__).resolve().parent.parent
REG_PATTERN = re.compile(r"^[A-Za-z0-9_-]{3,30}$")
SESSION_SECONDS = 8 * 60 * 60


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=12, max_length=256)


class Signup(Credentials):
    name: str = Field(min_length=2, max_length=100)
    setup_key: str = Field(min_length=1)


class PatientCreate(BaseModel):
    registration: str = Field(min_length=3, max_length=30)


class SummaryRequest(BaseModel):
    confirm_external_processing: bool


class DocumentVerification(BaseModel):
    registration: str


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_env_file(path: Path) -> None:
    """Read simple key=value settings; existing environment values take precedence."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def normalize_registration(value: str) -> str:
    value = value.strip()
    if not REG_PATTERN.fullmatch(value):
        raise HTTPException(422, "Registration number must contain 3–30 letters, digits, - or _.")
    return value


def password_hash(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt$16384$8$1${salt.hex()}${digest.hex()}"


def password_matches(password: str, encoded: str) -> bool:
    try:
        algorithm, n, r, p, salt, expected = encoded.split("$")
        if algorithm != "scrypt" or (int(n), int(r), int(p)) != (16384, 8, 1):
            return False
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p))
        return hmac.compare_digest(digest, bytes.fromhex(expected))
    except (ValueError, TypeError):
        return False


def create_app(db_path: Path | None = None, pdf_directory: Path | None = None, setup_key: str | None = None,
               extractor=None, document_source=None, summarizer=None, messenger=None) -> FastAPI:
    load_env_file(ROOT / ".env")
    db = Path(db_path or os.getenv("DATABASE_PATH", "data/patient_memory.db"))
    pdfs = Path(pdf_directory or os.getenv("PDF_DIRECTORY", "patient_pdfs"))
    if not db.is_absolute():
        db = ROOT / db
    if not pdfs.is_absolute():
        pdfs = ROOT / pdfs
    db.parent.mkdir(parents=True, exist_ok=True)
    pdfs.mkdir(parents=True, exist_ok=True)
    pdfs = pdfs.resolve()
    admin_key = setup_key if setup_key is not None else os.getenv("ADMIN_SETUP_KEY", "")
    cookie_secure = os.getenv("COOKIE_SECURE", "false").lower() == "true"
    processing_enabled = os.getenv("GPT_PROCESSING_ENABLED", "false").lower() == "true" or extractor is not None
    extractor = extractor or (lambda path, reg, count: extract_with_browser(
        path, reg, count, os.getenv("CHROME_CDP_ENDPOINT", "http://127.0.0.1:9222")))
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="clinical-processing")
    index_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pdf-index")

    @contextmanager
    def connection():
        conn = sqlite3.connect(db, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    with connection() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS admins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                admin_id INTEGER NOT NULL REFERENCES admins(id) ON DELETE CASCADE,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS patients (
                registration TEXT PRIMARY KEY,
                filename TEXT NOT NULL UNIQUE,
                created_at INTEGER NOT NULL,
                created_by INTEGER NOT NULL REFERENCES admins(id)
            );
            CREATE TABLE IF NOT EXISTS summary_jobs (
                id TEXT PRIMARY KEY,
                registration TEXT NOT NULL REFERENCES patients(registration),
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
            CREATE TABLE IF NOT EXISTS indexed_documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT NOT NULL UNIQUE,
                checksum TEXT NOT NULL,
                scan_date TEXT,
                page_count INTEGER NOT NULL,
                candidates_json TEXT NOT NULL,
                unreadable_json TEXT NOT NULL,
                status TEXT NOT NULL,
                verified_registration TEXT,
                reviewed_by INTEGER REFERENCES admins(id),
                updated_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_document_verified ON indexed_documents(verified_registration);
            CREATE TABLE IF NOT EXISTS index_runs (
                id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                scanned INTEGER NOT NULL DEFAULT 0,
                indexed INTEGER NOT NULL DEFAULT 0,
                errors INTEGER NOT NULL DEFAULT 0,
                started_at INTEGER NOT NULL,
                finished_at INTEGER
            );
        """)

    app = FastAPI(title="Patient Memory Admin", docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def private_api_responses(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def require_admin(session: Annotated[str | None, Cookie(alias="pm_session")] = None) -> sqlite3.Row:
        if not session:
            raise HTTPException(401, "Sign in required")
        token_digest = hashlib.sha256(session.encode()).hexdigest()
        with connection() as conn:
            row = conn.execute("""SELECT admins.id, admins.name, admins.email FROM sessions
                JOIN admins ON admins.id = sessions.admin_id
                WHERE token_hash=? AND expires_at>?""", (token_digest, int(time.time()))).fetchone()
        if not row:
            raise HTTPException(401, "Session expired; sign in again")
        return row

    def check_origin(request: Request) -> None:
        # Browsers send Origin on fetch POST requests; reject foreign and absent origins.
        origin = request.headers.get("origin")
        if not origin or origin.rstrip("/") != str(request.base_url).rstrip("/"):
            raise HTTPException(403, "Invalid request origin")

    @app.get("/", response_class=HTMLResponse)
    def homepage():
        return (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")

    @app.get("/assets/clinical.css")
    def clinical_css():
        return FileResponse(ROOT / "frontend" / "clinical.css", media_type="text/css",
                            headers={"Cache-Control": "no-store"})

    @app.get("/assets/clinical.js")
    def clinical_js():
        return FileResponse(ROOT / "frontend" / "clinical.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/setup-status")
    def setup_status():
        with connection() as conn:
            count = conn.execute("SELECT COUNT(*) FROM admins").fetchone()[0]
        return {"admin_exists": bool(count), "setup_configured": bool(admin_key and len(admin_key) >= 20)}

    @app.post("/api/auth/signup", status_code=201)
    def signup(payload: Signup, request: Request):
        check_origin(request)
        if len(admin_key) < 20 or not hmac.compare_digest(payload.setup_key, admin_key):
            raise HTTPException(403, "Valid admin setup key required")
        email = payload.email.strip().lower()
        if "@" not in email or email.startswith("@"):
            raise HTTPException(422, "Valid email required")
        with connection() as conn:
            try:
                conn.execute("INSERT INTO admins (name,email,password_hash,created_at) VALUES (?,?,?,?)",
                             (payload.name.strip(), email, password_hash(payload.password), int(time.time())))
            except sqlite3.IntegrityError:
                raise HTTPException(409, "Account already exists")
        return {"message": "Account created; please sign in"}

    @app.post("/api/auth/login")
    def login(payload: Credentials, request: Request, response: Response):
        check_origin(request)
        with connection() as conn:
            row = conn.execute("SELECT id,password_hash FROM admins WHERE email=?", (payload.email.strip().lower(),)).fetchone()
            if not row or not password_matches(payload.password, row["password_hash"]):
                raise HTTPException(401, "Invalid email or password")
            token = secrets.token_urlsafe(32)
            conn.execute("DELETE FROM sessions WHERE admin_id=?", (row["id"],))
            conn.execute("INSERT INTO sessions VALUES (?,?,?)", (hashlib.sha256(token.encode()).hexdigest(), row["id"], int(time.time()) + SESSION_SECONDS))
        response.set_cookie("pm_session", token, httponly=True, secure=cookie_secure, samesite="strict", max_age=SESSION_SECONDS, path="/")
        return {"message": "Signed in"}

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response, admin=Depends(require_admin), session: Annotated[str | None, Cookie(alias="pm_session")] = None):
        check_origin(request)
        with connection() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(session.encode()).hexdigest(),))
        response.delete_cookie("pm_session", path="/")
        return {"message": "Signed out"}

    @app.get("/api/auth/me")
    def me(admin=Depends(require_admin)):
        return {"id": admin["id"], "name": admin["name"], "email": admin["email"]}

    @app.get("/api/gpt/status")
    def gpt_status(admin=Depends(require_admin)):
        endpoint = os.getenv("CHROME_CDP_ENDPOINT", "http://127.0.0.1:9222")
        return {"enabled": processing_enabled, **chrome_status(endpoint)}

    @app.post("/api/patients", status_code=201)
    def register_patient(payload: PatientCreate, request: Request, admin=Depends(require_admin)):
        check_origin(request)
        registration = normalize_registration(payload.registration)
        filename = f"{registration}.pdf"
        with connection() as conn:
            try:
                conn.execute("INSERT INTO patients VALUES (?,?,?,?)", (registration, filename, int(time.time()), admin["id"]))
            except sqlite3.IntegrityError:
                raise HTTPException(409, "Patient already registered")
        return {"registration": registration, "filename": filename}

    def safe_pdf(filename: str) -> Path | None:
        candidate = pdfs / filename
        # Reject symlinks and any file resolved outside the designated PDF directory.
        if candidate.is_symlink() or not candidate.is_file() or candidate.resolve().parent != pdfs:
            return None
        with candidate.open("rb") as file:
            if file.read(5) != b"%PDF-":
                return None
        return candidate

    def run_index(run_id: str):
        scanned = indexed = errors = 0
        try:
            for path in sorted(pdfs.iterdir()):
                if not path.name.lower().endswith(".pdf") or not safe_pdf(path.name):
                    continue
                scanned += 1
                try:
                    digest = file_sha256(path)
                    with connection() as conn:
                        old = conn.execute("SELECT checksum FROM indexed_documents WHERE filename=?", (path.name,)).fetchone()
                    if old and old["checksum"] == digest:
                        continue
                    result = inspect_pdf(path)
                    with connection() as conn:
                        duplicate = conn.execute("SELECT id FROM indexed_documents WHERE checksum=? AND filename<>? LIMIT 1",
                                                 (digest, path.name)).fetchone()
                        status = "duplicate" if duplicate else result.status
                        # A changed PDF loses its prior verification until reviewed again.
                        conn.execute("""INSERT INTO indexed_documents
                          (filename,checksum,scan_date,page_count,candidates_json,unreadable_json,status,verified_registration,reviewed_by,updated_at)
                          VALUES (?,?,?,?,?,?,?,NULL,NULL,?)
                          ON CONFLICT(filename) DO UPDATE SET checksum=excluded.checksum,
                          scan_date=excluded.scan_date,page_count=excluded.page_count,
                          candidates_json=excluded.candidates_json,unreadable_json=excluded.unreadable_json,
                          status=excluded.status,verified_registration=NULL,reviewed_by=NULL,updated_at=excluded.updated_at""",
                          (path.name, digest, result.scan_date, result.page_count,
                           json.dumps(result.registrations), json.dumps(result.unreadable_pages), status, int(time.time())))
                    indexed += 1
                except Exception:
                    errors += 1
                finally:
                    with connection() as conn:
                        conn.execute("UPDATE index_runs SET scanned=?,indexed=?,errors=? WHERE id=?",
                                     (scanned, indexed, errors, run_id))
            with connection() as conn:
                conn.execute("UPDATE index_runs SET status='completed',finished_at=? WHERE id=?", (int(time.time()), run_id))
        except Exception:
            with connection() as conn:
                conn.execute("UPDATE index_runs SET status='failed',finished_at=? WHERE id=?", (int(time.time()), run_id))

    @app.post("/api/index/start", status_code=202)
    def start_index(request: Request, admin=Depends(require_admin)):
        check_origin(request)
        with connection() as conn:
            active = conn.execute("SELECT id FROM index_runs WHERE status='running'").fetchone()
            if active:
                raise HTTPException(409, "Indexing already in progress")
            run_id = secrets.token_hex(12)
            conn.execute("INSERT INTO index_runs (id,status,started_at) VALUES (?,'running',?)",
                         (run_id, int(time.time())))
        index_executor.submit(run_index, run_id)
        return {"id": run_id, "status": "running"}

    @app.get("/api/index/status/{run_id}")
    def index_status(run_id: str, admin=Depends(require_admin)):
        with connection() as conn:
            row = conn.execute("SELECT * FROM index_runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Index run not found")
        return dict(row)

    def document_info(row):
        return {"id": row["id"], "filename": row["filename"], "scan_date": row["scan_date"],
                "page_count": row["page_count"], "candidates": json.loads(row["candidates_json"]),
                "unreadable_pages": json.loads(row["unreadable_json"]), "status": row["status"],
                "verified_registration": row["verified_registration"]}

    @app.get("/api/index/documents")
    def index_documents(registration: str | None = None, admin=Depends(require_admin)):
        if registration:
            registration = normalize_registration(registration)
        with connection() as conn:
            rows = conn.execute("SELECT * FROM indexed_documents ORDER BY updated_at DESC,id DESC LIMIT 10000").fetchall()
        result = [document_info(row) for row in rows]
        if registration:
            result = [doc for doc in result if registration in doc["candidates"] or doc["verified_registration"] == registration]
        return {"documents": result}

    @app.post("/api/index/documents/{document_id}/verify")
    def verify_document(document_id: int, payload: DocumentVerification, request: Request, admin=Depends(require_admin)):
        check_origin(request)
        registration = normalize_registration(payload.registration)
        with connection() as conn:
            row = conn.execute("SELECT * FROM indexed_documents WHERE id=?", (document_id,)).fetchone()
            if not row:
                raise HTTPException(404, "Indexed document not found")
            candidates = json.loads(row["candidates_json"])
            if row["status"] in ("conflict", "duplicate"):
                raise HTTPException(409, "Conflicting or duplicate PDF cannot be verified as an independent patient document")
            if registration not in candidates:
                raise HTTPException(422, "Registration must match an extracted candidate")
            path = safe_pdf(row["filename"])
            if not path or file_sha256(path) != row["checksum"]:
                raise HTTPException(409, "Source PDF changed; run index again")
            conn.execute("UPDATE indexed_documents SET status='verified',verified_registration=?,reviewed_by=?,updated_at=? WHERE id=?",
                         (registration, admin["id"], int(time.time()), document_id))
        return {"status": "verified", "registration": registration}

    @app.get("/api/index/documents/{document_id}/pdf")
    def indexed_pdf(document_id: int, admin=Depends(require_admin)):
        with connection() as conn:
            row = conn.execute("SELECT filename,checksum FROM indexed_documents WHERE id=?", (document_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Indexed document not found")
        path = safe_pdf(row["filename"])
        if not path or file_sha256(path) != row["checksum"]:
            raise HTTPException(409, "Source PDF changed; reindex")
        return FileResponse(path, media_type="application/pdf", headers={
            "Content-Disposition": "inline", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @app.get("/api/patients/{registration}")
    def find_patient(registration: str, admin=Depends(require_admin)):
        registration = normalize_registration(registration)
        with connection() as conn:
            row = conn.execute("SELECT registration,filename FROM patients WHERE registration=?", (registration,)).fetchone()
        if not row:
            raise HTTPException(404, "Registration number not found in patient registry")
        path = safe_pdf(row["filename"])
        return {"registration": row["registration"], "filename": row["filename"], "pdf_available": path is not None,
                "pdf_url": f"/api/patients/{registration}/pdf" if path else None}

    @app.get("/api/patients/{registration}/pdf")
    def view_pdf(registration: str, admin=Depends(require_admin)):
        registration = normalize_registration(registration)
        with connection() as conn:
            row = conn.execute("SELECT filename FROM patients WHERE registration=?", (registration,)).fetchone()
        if not row:
            raise HTTPException(404, "Patient not registered")
        path = safe_pdf(row["filename"])
        if not path:
            raise HTTPException(404, "PDF not found or invalid")
        return FileResponse(path, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{row["filename"]}"',
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"})

    def patient_pdf(registration: str) -> Path:
        registration = normalize_registration(registration)
        with connection() as conn:
            row = conn.execute("SELECT filename FROM patients WHERE registration=?", (registration,)).fetchone()
        if not row:
            raise HTTPException(404, "Patient not registered")
        path = safe_pdf(row["filename"])
        if not path:
            raise HTTPException(404, "Patient PDF missing or invalid")
        return path

    def process_summary(job_id: str, registration: str, path: Path, expected_hash: str, page_count: int):
        try:
            with connection() as conn:
                conn.execute("UPDATE summary_jobs SET status='processing' WHERE id=?", (job_id,))
            raw = extractor(path, registration, page_count)
            with connection() as conn:
                conn.execute("UPDATE summary_jobs SET status='validating' WHERE id=?", (job_id,))
            summary = parse_clinical_response(raw, registration, page_count, [path.name])
            if file_sha256(path) != expected_hash:
                raise ValueError("PDF changed during processing; start a new job")
            with connection() as conn:
                status = "identity_conflict" if summary.get("identity", {}).get("status") == "conflict" else "needs_review"
                conn.execute("UPDATE summary_jobs SET status=?,summary_json=? WHERE id=?",
                             (status, json.dumps(summary, ensure_ascii=False), job_id))
        except Exception as exc:
            # Avoid persisting patient content, tokens or browser internals in error messages.
            error = "GPT processing or validation failed; inspect local worker and retry"
            if isinstance(exc, (ClinicalResponseError, ValueError)):
                error = str(exc)[:220]
            with connection() as conn:
                conn.execute("UPDATE summary_jobs SET status='failed',error_message=? WHERE id=?", (error, job_id))

    @app.post("/api/patients/{registration}/summary-jobs", status_code=202)
    def create_summary_job(registration: str, payload: SummaryRequest, request: Request, admin=Depends(require_admin)):
        check_origin(request)
        registration = normalize_registration(registration)
        if not processing_enabled:
            raise HTTPException(503, "GPT processing disabled; configure and explicitly enable it")
        if payload.confirm_external_processing is not True:
            raise HTTPException(422, "Explicit confirmation of authorized external processing is required")
        path = patient_pdf(registration)
        try:
            page_count = len(PdfReader(str(path), strict=False).pages)
        except Exception:
            raise HTTPException(422, "Unable to read PDF pages")
        if not 1 <= page_count <= 300:
            raise HTTPException(422, "PDF must contain 1 to 300 pages")
        digest = file_sha256(path)
        with connection() as conn:
            active = conn.execute("SELECT id FROM summary_jobs WHERE registration=? AND status IN ('queued','processing','validating')", (registration,)).fetchone()
            if active:
                raise HTTPException(409, "A summary job is already processing for this patient")
            job_id = secrets.token_hex(16)
            conn.execute("""INSERT INTO summary_jobs
              (id,registration,pdf_sha256,page_count,status,created_by,created_at)
              VALUES (?,?,?,?,?,?,?)""", (job_id, registration, digest, page_count, "queued", admin["id"], int(time.time())))
        executor.submit(process_summary, job_id, registration, path, digest, page_count)
        return {"id": job_id, "status": "queued"}

    @app.get("/api/patients/{registration}/summary")
    def latest_summary(registration: str, admin=Depends(require_admin)):
        registration = normalize_registration(registration)
        patient_pdf(registration)
        with connection() as conn:
            row = conn.execute("SELECT * FROM summary_jobs WHERE registration=? ORDER BY created_at DESC,rowid DESC LIMIT 1", (registration,)).fetchone()
        if not row:
            return {"status": "not_started", "summary": None}
        path = patient_pdf(registration)
        current_hash = file_sha256(path)
        stale = current_hash != row["pdf_sha256"]
        return {"id": row["id"], "status": "stale" if stale else row["status"],
                "summary": (load_stored_summary(row["summary_json"], registration,
                                                path.name, row["page_count"])
                            if row["summary_json"] and not stale else None),
                "error": row["error_message"], "reviewed_at": row["reviewed_at"]}

    @app.post("/api/patients/{registration}/summary/{job_id}/approve")
    def approve_summary(registration: str, job_id: str, request: Request, admin=Depends(require_admin)):
        check_origin(request)
        path = patient_pdf(registration)
        with connection() as conn:
            row = conn.execute("SELECT status,pdf_sha256,summary_json,page_count FROM summary_jobs WHERE id=? AND registration=?", (job_id, registration)).fetchone()
            if not row:
                raise HTTPException(404, "Summary job not found")
            if row["status"] != "needs_review":
                raise HTTPException(409, "Only a pending-review summary may be approved")
            normalized = (load_stored_summary(row["summary_json"], registration, path.name,
                                              row["page_count"]) if row["summary_json"] else {})
            if normalized.get("schema_version") not in ("1.0", "2.0", "legacy-json"):
                raise HTTPException(409, "This history requires regeneration before approval")
            if normalized.get("identity", {}).get("status") == "conflict":
                raise HTTPException(409, "Patient identity conflict requires reconciliation before approval")
            if file_sha256(path) != row["pdf_sha256"]:
                raise HTTPException(409, "Source PDF changed; regenerate summary")
            conn.execute("UPDATE summary_jobs SET status='approved',reviewed_by=?,reviewed_at=? WHERE id=?",
                         (admin["id"], int(time.time()), job_id))
        return {"status": "approved"}

    # --- WhatsApp + doctor inbox: sources and providers come from the environment unless injected ---
    if document_source is None:
        folder, creds = os.getenv("GDRIVE_FOLDER_ID", ""), os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "")
        if folder and creds and Path(creds).is_file():
            document_source = DriveSource(folder, creds)
        else:
            if folder or creds:
                print(f"WARNING: Google Drive is configured but the key file {creds!r} was not found; "
                      "using local patient_pdfs instead.", flush=True)
            document_source = LocalSource(pdfs)
    if summarizer is None and os.getenv("OPENAI_API_KEY") and \
            os.getenv("OPENAI_PROCESSING_ENABLED", "false").lower() == "true":
        from .summarizer import summarize_with_openai
        key, model = os.environ["OPENAI_API_KEY"], os.getenv("OPENAI_MODEL", "gpt-4o")
        summarizer = lambda blobs, reg, pages: summarize_with_openai(blobs, reg, pages, key, model)
    if messenger is None:
        token, number_id = os.getenv("WHATSAPP_TOKEN", ""), os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
        messenger = MetaMessenger(token, number_id) if token and number_id else SimulatedMessenger()
    register_source_history(app, connection, require_admin, check_origin, document_source, safe_pdf,
                            extractor, executor, processing_enabled)
    register_inbox(app, connection, require_admin, check_origin, ROOT, document_source, summarizer, messenger)

    return app


app = create_app()
