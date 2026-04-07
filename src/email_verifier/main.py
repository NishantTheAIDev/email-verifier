"""
Email Verification API  –  FastAPI + ZeroBounce-style engine
============================================================

Endpoints
---------
GET  /                        → Serve the UI
GET  /health                  → Health check
POST /verify                  → Verify a single email
POST /verify/bulk             → Verify up to 100 emails (JSON body)
POST /verify/bulk/upload      → Verify emails from uploaded CSV or XLSX file

Run
---
    uvicorn main:app --reload --port 8000
"""

import csv
import dataclasses
import io
import json
import logging
import uuid
from functools import lru_cache
from pathlib import Path

import redis.asyncio as redis
from celery.result import AsyncResult
from fastapi import FastAPI, HTTPException, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse

from .cache import get_cached, set_cache
from .models import (
    SingleVerifyRequest,
    BulkVerifyRequest,
    VerifyResponse,
    HealthResponse,
)
from .tasks import verify_email_task
from .verifier import EmailVerifier, VerificationResult
from .worker import celery_app
# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------

VERSION = "1.0.0"

r = redis.Redis(host="redis", port=6379, db=4)

app = FastAPI(
    title="Email Verifier API",
    description="ZeroBounce-style email verification: MX checks, SMTP probing, disposable detection, confidence scoring.",
    version=VERSION,
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@lru_cache(maxsize=1)
def get_verifier() -> EmailVerifier:
    return EmailVerifier(smtp_timeout=8.0, dns_timeout=5.0, retry_smtp=1)


def result_to_response(r: VerificationResult) -> VerifyResponse:
    return VerifyResponse(**dataclasses.asdict(r))


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/health", response_model=HealthResponse, tags=["Meta"])
async def health():
    return HealthResponse(status="ok", version=VERSION)


@app.post("/verify")
async def verify_single(body: SingleVerifyRequest):
    logger.info("Verifying single email: %s", body.email)
    cached = await get_cached(body.email)
    if cached:
        logger.info("Cache hit for email: %s", body.email)
        return cached

    task = verify_email_task.delay(body.email)
    logger.info("Queued task for email: %s, job_id: %s", body.email, task.id)
    return {"job_id": task.id}


@app.post("/verify/bulk", tags=["Verification"])
async def verify_bulk(body: BulkVerifyRequest):
    """
    Queue bulk email verification jobs.
    Returns job IDs instead of blocking response.
    """
    logger.info("Bulk verify request with %d emails", len(body.emails))

    batch_id = str(uuid.uuid4())
    job_ids = []

    for email in body.emails:
        task = verify_email_task.delay(email)
        job_ids.append(task.id)

    # store mapping
    await r.set(batch_id, json.dumps(job_ids), ex=3600)
    logger.info("Created batch_id: %s with %d jobs", batch_id, len(job_ids))

    return {"status": "queued", "batch_id": batch_id, "total": len(job_ids)}


@app.post("/verify/bulk/upload", tags=["Verification"])
async def verify_bulk_upload(file: UploadFile = File(...)):
    """
    Upload a CSV or XLSX file with an 'email' column.
    Queues verification jobs instead of processing inline.
    """

    filename = (file.filename or "").lower()
    logger.info("Bulk upload started: file %s", filename)
    contents = await file.read()

    emails: list[str] = []

    # ── CSV ──────────────────────────────────────────────────────────────
    if filename.endswith(".csv"):
        try:
            text = contents.decode("utf-8-sig")
            reader = csv.DictReader(io.StringIO(text))
            col = _find_email_column(reader.fieldnames or [])

            if col is None:
                logger.warning("No email column found in CSV: %s", filename)
                raise HTTPException(422, "No 'email' column found")

            for row in reader:
                val = (row.get(col) or "").strip()
                if val:
                    emails.append(val)

        except UnicodeDecodeError:
            logger.warning("CSV decode error for file: %s", filename)
            raise HTTPException(422, "CSV must be UTF-8 encoded")

    # ── XLSX ─────────────────────────────────────────────────────────────
    elif filename.endswith((".xlsx", ".xls")):
        try:
            import openpyxl

            wb = openpyxl.load_workbook(
                io.BytesIO(contents), read_only=True, data_only=True
            )
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))

            if not rows:
                logger.warning("Empty spreadsheet: %s", filename)
                raise HTTPException(422, "Spreadsheet is empty")

            headers = [str(c).strip() if c else "" for c in rows[0]]
            col_idx = _find_email_column_index(headers)

            if col_idx is None:
                logger.warning("No email column found in XLSX: %s", filename)
                raise HTTPException(422, "No 'email' column found")

            for row in rows[1:]:
                val = str(row[col_idx]).strip() if row[col_idx] else ""
                if val and val.lower() != "none":
                    emails.append(val)

            wb.close()

        except ImportError:
            logger.error("openpyxl not installed")
            raise HTTPException(500, "openpyxl not installed")
        except Exception as e:
            logger.warning("Excel parse error for file %s: %s", filename, e)
            raise HTTPException(422, f"Excel parse error: {e}")

    else:
        logger.warning("Unsupported file type: %s", filename)
        raise HTTPException(422, "Unsupported file type")

    # ── VALIDATION ───────────────────────────────────────────────────────
    if not emails:
        logger.warning("No emails found in file: %s", filename)
        raise HTTPException(422, "No emails found")

    if len(emails) > 500:
        logger.warning("Too many emails in file %s: %d", filename, len(emails))
        raise HTTPException(422, f"Too many emails ({len(emails)})")

    # ── DEDUP ────────────────────────────────────────────────────────────
    seen = set()
    unique = []

    for e in emails:
        el = e.strip().lower()
        if el and el not in seen:
            seen.add(el)
            unique.append(el)

    # ── QUEUE JOBS (KEY CHANGE) ───────────────────────────────────────
    batch_id = str(uuid.uuid4())
    job_ids = []

    for email in unique:
        task = verify_email_task.delay(email)
        job_ids.append(task.id)

    # store mapping
    await r.set(batch_id, json.dumps(job_ids), ex=3600)
    logger.info(
        "Bulk upload completed: file %s, extracted %d emails, unique %d, batch_id %s",
        filename,
        len(emails),
        len(unique),
        batch_id,
    )

    return {"status": "queued", "batch_id": batch_id, "total": len(job_ids)}


@app.get("/result/{job_id}")
def get_result(job_id: str):
    logger.info("Retrieving result for job_id: %s", job_id)
    result = AsyncResult(job_id, app=celery_app)

    if result.ready():
        data = result.result
        set_cache(data["email"], data)
        logger.info("Result ready for job_id: %s, email: %s", job_id, data["email"])
        return {"status": "done", "result": data}

    logger.info("Result not ready for job_id: %s", job_id)
    return {"status": "processing"}


@app.get("/bulk/result/{batch_id}")
async def get_bulk_result(batch_id: str):
    logger.info("Retrieving bulk result for batch_id: %s", batch_id)
    data = await r.get(batch_id)

    if not data:
        logger.warning("Batch not found: %s", batch_id)
        return {"status": "not_found"}

    job_ids = json.loads(data)

    results = []
    completed = 0

    for job_id in job_ids:
        res = AsyncResult(job_id, app=celery_app)

        if res.ready():
            completed += 1
            results.append(res.result)

    total = len(job_ids)
    progress = int((completed / total) * 100)

    if completed < total:
        logger.info(
            "Bulk result processing: batch_id %s, progress %d%%", batch_id, progress
        )
        return {
            "status": "processing",
            "progress": progress,
            "completed": completed,
            "total": total,
            "results": results,
        }

    # aggregate stats
    counts = {"valid": 0, "risky": 0, "invalid": 0, "unknown": 0}

    for r_ in results:
        counts[r_["status"]] += 1

    avg = round(sum(r_["confidence_score"] for r_ in results) / total, 1)
    logger.info(
        "Bulk result completed: batch_id %s, valid %d, risky %d, invalid %d, avg_conf %.1f",
        batch_id,
        counts["valid"],
        counts["risky"],
        counts["invalid"],
        avg,
    )

    return {
        "status": "completed",
        "progress": 100,
        "total": total,
        "completed": total,
        "valid": counts["valid"],
        "risky": counts["risky"],
        "invalid": counts["invalid"],
        "unknown": counts["unknown"],
        "average_confidence": avg,
        "results": results,
    }


# ---------------------------------------------------------------------------
# Column-name helpers (case-insensitive, strip whitespace)
# ---------------------------------------------------------------------------


def _find_email_column(fieldnames: list[str]) -> str | None:
    for f in fieldnames:
        if f.strip().lower() == "email":
            return f
    return None


def _find_email_column_index(headers: list[str]) -> int | None:
    for i, h in enumerate(headers):
        if h.strip().lower() == "email":
            return i
    return None


# ---------------------------------------------------------------------------
# Serve the UI
# ---------------------------------------------------------------------------


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def ui():
    html_path = Path(__file__).parent / "static" / "index.html"
    if html_path.exists():
        return HTMLResponse(html_path.read_text())
    return HTMLResponse(
        "<h1>Email Verifier API</h1><p>Visit <a href='/docs'>/docs</a></p>"
    )


def main():
    import uvicorn

    uvicorn.run("email_verifier.main:app", host="0.0.0.0", port=8000, reload=True)


if __name__ == "__main__":
    main()
