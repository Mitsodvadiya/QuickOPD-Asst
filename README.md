# Patient Memory Admin — Local MVP

A local-only FastAPI + SQLite application with the original four working modules:

1. Administrator signup, login, logout, and expiring HTTP-only session cookies.
2. Patient registry keyed by hospital registration number.
3. Exact filename retrieval from a local PDF directory (`213862.pdf`).
4. Authenticated in-dashboard PDF preview and new-tab viewing.

An additional **clinical history module** now provides:

5. A controlled GPT summarization job for the registered PDF, using an existing Chrome session through Playwright/CDP (no OpenAI API key).
6. Structured, date-wise encounters with reports, clinical findings, past prescriptions, follow-up, alerts, uncertainties, PDF page references and excerpts.
7. SQLite job state, checksums, validation, status polling, stale-document detection, and explicit clinician approval.

The **OCR identity indexing layer** additionally:

8. Scans every local PDF and looks for the registration number *inside* its pages, never treating scanner filename suffixes as patient numbers.
9. Handles both selectable PDF text and image-only PDFs using Tesseract OCR, recording page-level registration candidates.
10. Indexes scan filenames, dates, content hashes, page counts and registration candidates in SQLite.
11. Detects conflicting patient numbers, missing identities and identical file content; staff verify a clean candidate by opening the original PDF.

**Not yet connected:** Google Drive OAuth and WhatsApp. The GS007-inspired browser automation adapter is implemented but **not verified against a live ChatGPT session**; current ChatGPT UI selectors may need adjustment. Do not use identifiable patient PDFs until the hospital has approved that external processing, the ChatGPT workspace/data policies, and the local system's security controls.

## Windows quick start

Install Python 3.11+ and open PowerShell in this folder.

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Open `.env` and replace `ADMIN_SETUP_KEY` with your own long random value (at least 20 characters). Keep the `.env` private. Do not reuse a password. `PDF_DIRECTORY` defaults to `patient_pdfs` and `DATABASE_PATH` defaults to `data/patient_memory.db`.

```powershell
python -m uvicorn patient_memory.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

Open **http://127.0.0.1:8000**. Select **Sign up**, enter the setup key once to create your administrator account, then sign in.

The `--no-access-log` flag prevents Uvicorn from printing patient registration numbers and filenames from request URLs.

Place a **non-sensitive test PDF** in `patient_pdfs`, named either `213862.pdf` or `REG_213862_2026-01-05_Test.pdf`. Search for `213862`, select the matching file, and click **View PDF**. Viewing and selected-file history do not require a patient registry entry.

## Optional GPT clinical history processing

This is an experimental browser-automation integration. It is OFF by default. Only enable it with synthetic/test PDFs until the institution explicitly authorizes the handling of identifiable clinical data.

1. Install dependencies with `pip install -r requirements.txt`.
2. To use the Chrome profile you already signed in with, enable remote debugging at `chrome://inspect/#remote-debugging` and set `CHROME_CDP_ENDPOINT=auto` in `.env`. QuickOPD reads Chrome's current local debugging port when each job starts. Chrome may ask you to allow the connection.

   Alternatively, start a **separate** Chrome user-data directory dedicated to this workflow and set `CHROME_CDP_ENDPOINT=http://127.0.0.1:9222`. For example, close any other browser instance using the dedicated directory, then run this from PowerShell (adjust the Chrome executable location as needed):

   ```powershell
   & "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 --user-data-dir="D:\patient-memory-chrome" https://chatgpt.com
   ```

3. Sign in to ChatGPT *manually* in the selected Chrome profile. Do not enter passwords into the Python app. If Chrome asks whether to allow remote debugging when a job starts, approve it in Chrome; the connection waits up to four minutes.
4. Confirm the ChatGPT workspace/account is approved to process the files and edit `.env` to set `GPT_PROCESSING_ENABLED=true`.
5. Restart FastAPI and open the dashboard. Search for a registration number and select the local PDF to process. `REG_...` filenames are supported; a patient registry entry is not required.
6. Tick the explicit external-processing authorization checkbox, then click **Generate history with GPT**.
7. Wait for status **Needs review**. Examine the PDF page citations, dates, medication entries and uncertainties. Only then select **Mark clinically reviewed and approve**.

The app uses one background Playwright worker and a new tab in the Chrome context. It attaches the selected PDF, waits for the filename to appear in the composer, fills the clinician's v1.0 clinical JSON prompt, waits for the Send button, clicks Send, confirms the message appeared, and waits until the assistant has stopped generating and its reply is stable. It then validates patient identity, JSON structure, source filenames and physical PDF page citations. ChatGPT's web UI can change, so selectors may require maintenance. Failures stay in the job record; they do not silently become approved summaries.

### Adaptive clinical workspace

New jobs request `schema_version: "1.0"` JSON with patient, clinical snapshot, diagnoses, latest status, clinical timeline, clinical sections, doctor attention, follow-up, uncertainties and extraction status. The server accepts structured extraction status and validates both single-page and `source_pages` citations against the selected PDF. The dashboard organizes populated sections into overview, timeline, medications and more details, including optional investigation trends. Source links open the authenticated PDF on the cited page. Earlier v2.0 histories remain readable with their existing adaptive layout and trends.

When extracted patient details, the filename, or identity verification flags disagree, the job stays in `identity_conflict`. The UI shows an unassigned document preview with an identity hold, and the approval endpoint refuses to approve it. An unrelated patient's page must remain excluded from the clinical history. The preview exists for manual reconciliation; it is not a patient chart entry.

The selected PDF's summary jobs are retained as versions. **Previous history versions** lets a signed-in doctor inspect older results without overwriting an approved result. New jobs pass through queued, processing, validating and needs-review states. Identity conflicts are isolated and cannot be approved. A changed PDF makes prior history stale. Existing Markdown summaries remain in the database and appear in a collapsed legacy viewer with a warning; regenerate them to get the structured dashboard. A newly returned Markdown response now fails validation.

The application does not independently prove patient identity or clinical correctness. The user must verify the PDF belongs to the registration and review every clinical finding before approval. A latest documented prescription does not establish current medication use. The OCR index remains available separately, and a matching verified OCR record with a conflicting registration blocks a new summary job.

The summary is stored as JSON inside the local SQLite database, which is **not encrypted**. This is suitable only for synthetic data during development. Production clinical records require encryption, access logs, retention rules, backup procedures, and institutional approval.

## Optional OCR indexing API

The OCR index routes remain available for future scanner workflows, but the dashboard no longer shows the separate scanned-PDF index panel. The selected-file history uses the chosen local PDF and does not independently verify its registration number. Staff must confirm the PDF belongs to the intended patient before authorizing external processing.

## Important rules

- The dashboard file search accepts an exact `213862.pdf` or a `REG_213862_...pdf` filename. It does not match `REG_2138621_...pdf` when searching for `213862`.
- The registry only indexes explicitly registered patients; it never lists arbitrary files from the folder.
- Files must be real PDFs (beginning with `%PDF-`). Symlinked files are rejected.
- The admin setup key permits new account creation. **Remove or rotate it after creating authorized accounts**; signup is disabled when the key is absent or shorter than 20 characters.
- Sessions last eight hours; a fresh login invalidates the previous session for that admin.
- Run on loopback (`127.0.0.1`) only. Configure HTTPS, an authorization policy, CSRF defense suitable for your deployment, audit logging, rate limits, and backup/encryption before hospital use.
- GPT can extract a draft history after explicit authorization; the app itself does not independently verify clinical correctness.
- The system never autonomously sends clinical advice or labels GPT output as verified. A clinician must approve it.

## Run tests

```powershell
python -m unittest discover -s tests -v
node tests/test_clinical_ui.js
```

The browser test uses synthetic records and requires Playwright Chromium. The raster OCR test requires Tesseract on PATH. Windows symlink tests require symlink privilege or Developer Mode.

## Later Google Drive integration

The folder ID is `1YcCp1Kj_QQPtIO_an7pdcopzmRLxt9Xc`, with filenames `REGISTRATION.pdf`. Google OAuth is on hold. Replace the PDF lookup adapter only after the Google OAuth backend and admin authorization are ready; never expose Google refresh tokens in frontend code.

## Docker quick start (no Python needed)

Double-click **start.bat** (or run `powershell -ExecutionPolicy Bypass -File start.ps1`). It opens a dedicated Chrome window on chatgpt.com (remote-debugging port 9223, profile kept in `%LocalAppData%\QuickOPD`), builds/starts the backend in Docker, and opens http://127.0.0.1:8010. Sign in to ChatGPT once in that Chrome window; the login is remembered. `stop.bat` stops the container.

The container reaches Chrome through `CHROME_CDP_ENDPOINT=http://host.docker.internal:9223` (set in `.env`). When you press **Generate history with GPT**, the app opens a new ChatGPT tab, attaches the PDF, writes the prompt, sends it and reads the reply. The header chip shows whether Chrome is connected.
