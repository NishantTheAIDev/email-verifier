# Email Verifier API

ZeroBounce-style email verification as a FastAPI service with Celery async processing, Redis caching, and SMTP verification.

## Project Architecture

- **FastAPI web service** (`main.py`) – Handles HTTP requests and **queues** async verification tasks to Celery/Redis
- **Celery workers** (`worker.py`, `tasks.py`) – **Processes** email verification jobs asynchronously (must be running!)
- **EmailVerifier** (`verifier.py`) – Core verification engine with DNS/MX lookups, SMTP probes, disposable detection, and confidence scoring
- **Redis** – Message broker and result backend for Celery task queue
- **Redis multi-DB setup**:
  - DB 0: Celery broker (task queue)
  - DB 1: Task results (where worker stores verification results)
  - DB 2: Cache (24h TTL)
  - DB 3: Rate limiting
  - DB 4: Batch mappings

### How It Works

```
User Request → FastAPI → Redis Queue → Celery Worker → Verification → Redis Results → UI Polls → Result
```

1. **User submits email** via UI or API
2. **FastAPI queues task** to Redis (non-blocking, returns job_id immediately)
3. **Celery worker** picks up task from Redis queue
4. **Worker runs verification** (DNS lookups, SMTP probe, etc.)
5. **Results stored** back in Redis
6. **UI polls** for result using job_id
7. **Result displayed** when ready

## Endpoints

| Method | Path                 | Description                              |
|--------|----------------------|------------------------------------------|
| GET    | `/`                  | Web UI                                   |
| GET    | `/health`            | Health check                             |
| POST   | `/verify`            | Verify a single email (async, returns job_id) |
| GET    | `/result/{job_id}`   | Poll single verification result          |
| POST   | `/verify/bulk`       | Verify up to 100 emails (async)          |
| POST   | `/verify/bulk/upload`| Verify emails from CSV/XLSX file         |
| GET    | `/bulk/result/{batch_id}` | Poll bulk verification progress     |
| GET    | `/docs`              | Swagger UI                               |
| GET    | `/redoc`             | ReDoc UI                                 |

## Setup

### Option 1: Docker (Recommended)

```bash
docker-compose up --build
```

This starts:
- Redis (localhost:6379)
- FastAPI app (localhost:8000)
- Celery worker

For subsequent runs:
```bash
docker-compose up
```

### Option 2: Local Development

⚠️ **Important:** You must run both FastAPI AND Celery worker for the full workflow to function.

1. **Install dependencies**:
   ```bash
   uv pip install --system .
   ```

2. **Start Redis** (required):
   ```bash
   redis-server
   ```

3. **Terminal 1 - Start FastAPI**:
   ```bash
   uvicorn email_verifier.main:app --reload --port 8000
   ```

4. **Terminal 2 - Start Celery worker** (required for verification to actually run):
   ```bash
   celery -A email_verifier.worker worker --loglevel=info
   ```

Then open http://localhost:8000

**What happens if you skip the worker?**
- FastAPI will queue tasks ✓
- UI will show "processing" ✓
- Tasks will **never be processed** ✗
- You'll get stuck on the loading screen forever ✗

## API Usage

### Single Email Verification

```bash
# Queue a verification (returns job_id)
curl -X POST http://localhost:8000/verify \
  -H "Content-Type: application/json" \
  -d '{"email": "user@gmail.com"}'

# Response:
# {"job_id": "abc123def456"}

# Poll for result (max 30 seconds)
curl http://localhost:8000/result/abc123def456
```

### Bulk Email Verification

**Via JSON (up to 100 emails)**:
```bash
curl -X POST http://localhost:8000/verify/bulk \
  -H "Content-Type: application/json" \
  -d '{"emails": ["user@gmail.com", "test@mailinator.com", "bad@@broken"]}'

# Response:
# {"batch_id": "xyz789"}

# Poll progress
curl http://localhost:8000/bulk/result/xyz789
```

**Via file upload (CSV/XLSX)**:
```bash
# Requires an 'email' column; max 500 rows
curl -X POST http://localhost:8000/verify/bulk/upload \
  -F "file=@emails.csv"
```

## Code Quality

### Ruff Linting & Formatting

This project uses [Ruff](https://github.com/astral-sh/ruff) for code quality and formatting. Execute all ruff commands through `uv run` for consistency.

**Check for linting issues**:
```bash
uv run ruff check src/
```

**Show fixable issues**:
```bash
uv run ruff check --show-fixes src/
```

**Auto-fix issues**:
```bash
uv run ruff check --fix src/
```

**Format code**:
```bash
uv run ruff format src/
```

**Check and format (combined)**:
```bash
uv run ruff check --fix src/ && uv run ruff format src/
```

All checks must pass before commits. Ruff is included in `pyproject.toml` dependencies.

## Verification Result

### Response Fields

```json
{
  "email": "user@gmail.com",
  "status": "valid",
  "sub_status": "inbox_verified",
  "confidence_score": 95.0,
  "is_valid_format": true,
  "is_disposable": false,
  "is_role_address": false,
  "is_reputable_domain": true,
  "mx_found": true,
  "mx_records": ["aspmx.l.google.com", "alt1.aspmx.l.google.com"],
  "smtp_reachable": true,
  "smtp_response_code": 250,
  "smtp_response_message": "OK",
  "catch_all": false,
  "domain": "gmail.com",
  "local_part": "user",
  "error": "",
  "checked_at": "2026-03-26T10:30:45.123Z"
}
```

### Verification Status Values

- **valid** – Inbox confirmed via SMTP; not a catch-all or role address
- **risky** – Deliverable but suspect (catch-all / disposable / role address)
- **invalid** – Will bounce (bad syntax / no MX records / 5xx SMTP rejection)
- **unknown** – MX records found but SMTP unreachable (port 25 blocked)

## Confidence Score Weights

| Signal               | Points |
|----------------------|--------|
| SMTP accepted        | +35    |
| MX record found      | +25    |
| Valid syntax         | +15    |
| Reputable domain     | +10    |
| Catch-all detected   | −15    |
| Role address         | −8     |
| Disposable domain    | −30    |
| 5xx SMTP rejection   | −40    |
| No MX records        | −20    |

Final score is clamped to 0–100 range and rounded to 1 decimal place.

## Important Notes

### SMTP Probing

Port 25 outbound is blocked by most residential ISPs and cloud providers (AWS, GCP, etc.). For full SMTP verification:
- Run on a VPS with port 25 open
- Or set `smtp_timeout` lower and rely on DNS + disposable domain checks
- Default `smtp_from` is `verify@example.com` (configurable via `EmailVerifier` constructor)

### Rate Limiting

SMTP probes are rate-limited per domain (5 probes per 60 seconds) to avoid getting your IP blocked. The rate limiter uses Redis DB 3 with atomic INCR/EXPIRE operations.

### Disposable & Role Domains

Domain lists (disposable, reputable, role prefixes) are hardcoded in `verifier.py`. Extend them as needed based on your use case.

### File Uploads

- Supported formats: CSV, XLSX
- Required column: `email`
- Max rows: 500
- Must be UTF-8 encoded

## Development Workflows

**Full stack dev** (with Docker):
```bash
docker-compose up --build
```

**API only dev** (local FastAPI):
```bash
redis-server &  # Start Redis in background
uvicorn email_verifier.main:app --reload --port 8000
```

**Worker only** (for debugging):
```bash
celery -A email_verifier.worker worker --loglevel=debug
```

**Testing locally**:
```bash
# Check Redis keys (DB 0–4)
redis-cli
> SELECT 0  # broker
> KEYS *
> SELECT 3  # rate limiter
> GET rate:gmail.com
```

## Environment Variables

- `REDIS_HOST` (default: `localhost`)
- `REDIS_PORT` (default: `6379`)
- `CELERY_BROKER_URL` (default: `redis://localhost:6379/0`)
- `CELERY_RESULT_BACKEND` (default: `redis://localhost:6379/1`)
