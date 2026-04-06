from __future__ import annotations
from typing import Optional
from pydantic import BaseModel, EmailStr, field_validator


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------

class SingleVerifyRequest(BaseModel):
    email: str

    @field_validator("email")
    @classmethod
    def strip_email(cls, v: str) -> str:
        return v.strip().lower()


class BulkVerifyRequest(BaseModel):
    emails: list[str]

    @field_validator("emails")
    @classmethod
    def clean_emails(cls, v: list[str]) -> list[str]:
        cleaned = [e.strip().lower() for e in v if e.strip()]
        if not cleaned:
            raise ValueError("emails list must not be empty")
        if len(cleaned) > 100:
            raise ValueError("max 100 emails per bulk request")
        return cleaned


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------

class VerifyResponse(BaseModel):
    email: str
    status: str
    sub_status: str
    confidence_score: float
    is_valid_format: bool
    is_disposable: bool
    is_role_address: bool
    is_reputable_domain: bool
    mx_found: bool
    mx_records: list[str]
    smtp_reachable: bool
    smtp_response_code: Optional[int]
    smtp_response_message: str
    catch_all: bool
    domain: str
    local_part: str
    error: str
    checked_at: str


class BulkVerifyResponse(BaseModel):
    total: int
    valid: int
    risky: int
    invalid: int
    unknown: int
    average_confidence: float
    results: list[VerifyResponse]


class HealthResponse(BaseModel):
    status: str
    version: str
