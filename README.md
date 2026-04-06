# Email Verifier API

ZeroBounce-style email verification as a FastAPI service.

## Endpoints

| Method | Path           | Description                        |
|--------|----------------|------------------------------------|
| GET    | `/`            | Web UI                             |
| GET    | `/health`      | Health check                       |
| POST   | `/verify`      | Verify a single email              |
| POST   | `/verify/bulk` | Verify up to 100 emails (parallel) |
| GET    | `/docs`        | Swagger UI                         |
| GET    | `/redoc`       | ReDoc UI                           |

## Setup

```bash
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

Then open http://localhost:8000

## Single verify

```bash
curl -X POST http://localhost:8000/verify \
  -H "Content-Type: application/json" \
  -d '{"email": "user@gmail.com"}'
```

## Bulk verify

```bash
curl -X POST http://localhost:8000/verify/bulk \
  -H "Content-Type: application/json" \
  -d '{"emails": ["user@gmail.com", "test@mailinator.com", "bad@@broken"]}'
```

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

## Status values

- **valid** — inbox confirmed
- **risky** — deliverable but suspect (catch-all / disposable / role)
- **invalid** — will bounce (bad syntax / no MX / 5xx)
- **unknown** — MX found but SMTP unreachable (port 25 blocked)

## Note on SMTP probing

Port 25 outbound is blocked by most residential ISPs and cloud providers
(AWS, GCP, etc.). For full SMTP verification run on a VPS with port 25
open, or set `smtp_timeout` lower and rely on DNS+disposable checks.
