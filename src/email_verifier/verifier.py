"""
Core email verification engine — DNS/MX, SMTP probe, disposable detection, confidence scoring.
"""

import re
import smtplib
import socket
import time
import random
import string
import datetime
from dataclasses import dataclass, field
from typing import Optional

import dns.resolver
from .rate_limiter import allow
import logging

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Domain lists
# ---------------------------------------------------------------------------

DISPOSABLE_DOMAINS: set[str] = {
    "mailinator.com",
    "guerrillamail.com",
    "guerrillamail.net",
    "guerrillamail.org",
    "guerrillamail.biz",
    "guerrillamail.de",
    "guerrillamail.info",
    "sharklasers.com",
    "guerrillamailblock.com",
    "grr.la",
    "spam4.me",
    "yopmail.com",
    "yopmail.fr",
    "cool.fr.nf",
    "jetable.fr.nf",
    "nospam.ze.tc",
    "nomail.xl.cx",
    "mega.zik.dj",
    "speed.1s.fr",
    "courriel.fr.nf",
    "moncourrier.fr.nf",
    "monemail.fr.nf",
    "monmail.fr.nf",
    "trashmail.com",
    "trashmail.at",
    "trashmail.io",
    "trashmail.me",
    "trashmail.net",
    "trashmail.org",
    "trashmail.xyz",
    "dispostable.com",
    "maildrop.cc",
    "throwam.com",
    "throwaway.email",
    "spamgourmet.com",
    "spamgourmet.net",
    "spamgourmet.org",
    "tempr.email",
    "temp-mail.org",
    "fakeinbox.com",
    "mailnull.com",
    "spamspot.com",
    "tempemail.net",
    "spamfree24.org",
    "noblepioneer.com",
    "10minutemail.com",
    "10minutemail.net",
    "10minutemail.org",
    "10minutemail.de",
    "10minutemail.ru",
    "mintemail.com",
    "discard.email",
    "discardmail.com",
    "discardmail.de",
    "spamgob.com",
    "mailexpire.com",
    "mytrashmail.com",
    "emailondeck.com",
    "getnada.com",
    "mohmal.com",
    "mailnesia.com",
    "spamfree24.de",
    "spamfree24.eu",
    "spamfree24.info",
    "spamfree24.net",
}

REPUTABLE_DOMAINS: set[str] = {
    "gmail.com",
    "googlemail.com",
    "yahoo.com",
    "yahoo.co.uk",
    "yahoo.fr",
    "yahoo.de",
    "yahoo.es",
    "yahoo.it",
    "hotmail.com",
    "hotmail.co.uk",
    "hotmail.fr",
    "hotmail.de",
    "outlook.com",
    "outlook.fr",
    "live.com",
    "msn.com",
    "icloud.com",
    "me.com",
    "mac.com",
    "apple.com",
    "protonmail.com",
    "protonmail.ch",
    "pm.me",
    "zoho.com",
    "aol.com",
    "mail.com",
    "gmx.com",
    "gmx.net",
    "fastmail.com",
    "fastmail.fm",
    "tutanota.com",
}

ROLE_PREFIXES: set[str] = {
    "admin",
    "administrator",
    "contact",
    "hello",
    "hi",
    "hola",
    "info",
    "mail",
    "mailer",
    "noreply",
    "no-reply",
    "postmaster",
    "root",
    "sales",
    "support",
    "webmaster",
    "help",
    "team",
    "billing",
    "marketing",
    "press",
    "hr",
    "jobs",
    "abuse",
    "privacy",
    "legal",
    "security",
    "feedback",
    "newsletter",
    "notifications",
    "alerts",
    "service",
    "services",
    "office",
}

EMAIL_RE = re.compile(
    r"^(?P<local>[a-zA-Z0-9._%+\-]+)"
    r"@"
    r"(?P<domain>[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,})$"
)


# ---------------------------------------------------------------------------
# Result model (plain dataclass — Pydantic models live in models.py)
# ---------------------------------------------------------------------------


@dataclass
class VerificationResult:
    email: str
    status: str = "unknown"
    sub_status: str = ""
    confidence_score: float = 0.0
    is_valid_format: bool = False
    is_disposable: bool = False
    is_role_address: bool = False
    is_reputable_domain: bool = False
    mx_found: bool = False
    mx_records: list[str] = field(default_factory=list)
    smtp_reachable: bool = False
    smtp_response_code: Optional[int] = None
    smtp_response_message: str = ""
    catch_all: bool = False
    domain: str = ""
    local_part: str = ""
    error: str = ""
    checked_at: str = field(
        default_factory=lambda: datetime.datetime.utcnow().isoformat() + "Z"
    )


# ---------------------------------------------------------------------------
# Verifier
# ---------------------------------------------------------------------------


class EmailVerifier:
    def __init__(
        self,
        smtp_timeout: float = 8.0,
        smtp_from: str = "verify@example.com",
        dns_timeout: float = 5.0,
        retry_smtp: int = 1,
    ):
        self.smtp_timeout = smtp_timeout
        self.smtp_from = smtp_from
        self.dns_timeout = dns_timeout
        self.retry_smtp = retry_smtp

    def verify(self, email: str) -> VerificationResult:
        email = email.strip().lower()
        logger.info("Starting verification for email: %s", email)
        result = VerificationResult(email=email)

        if not self._check_syntax(email, result):
            result.status = "invalid"
            result.sub_status = "bad_syntax"
            logger.info("Verification failed for %s: bad syntax", email)
            return result

        self._check_disposable(result)
        self._check_mx(result)

        if result.mx_found:
            self._check_smtp(result)

        # if result.smtp_reachable and not result.catch_all:
        #     self._detect_catch_all(result)

        self._check_role(result)
        self._check_reputation(result)
        self._compute_score_and_status(result)
        logger.info(
            "Verification completed for %s: status %s, score %.1f",
            email,
            result.status,
            result.confidence_score,
        )
        return result

    def _check_syntax(self, email: str, result: VerificationResult) -> bool:
        m = EMAIL_RE.match(email)
        if not m:
            result.is_valid_format = False
            return False
        result.is_valid_format = True
        result.local_part = m.group("local")
        result.domain = m.group("domain")
        return True

    def _check_disposable(self, result: VerificationResult) -> None:
        result.is_disposable = result.domain in DISPOSABLE_DOMAINS

    def _check_mx(self, result: VerificationResult) -> None:
        resolver = dns.resolver.Resolver()
        resolver.lifetime = self.dns_timeout
        try:
            answers = resolver.resolve(result.domain, "MX")
            mx_list = sorted(answers, key=lambda r: r.preference)
            result.mx_records = [str(r.exchange).rstrip(".") for r in mx_list]
            result.mx_found = bool(result.mx_records)
            logger.debug("MX found for %s: %s", result.domain, result.mx_records)
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            result.mx_found = False
            result.error = "no_mx_records"
            logger.warning("MX lookup failed for %s: no MX records", result.domain)
        except dns.resolver.Timeout:
            result.mx_found = False
            result.error = "dns_timeout"
            logger.warning("MX lookup timeout for %s", result.domain)
        except Exception as exc:
            result.mx_found = False
            result.error = f"dns_error: {exc}"
            logger.error("MX lookup error for %s: %s", result.domain, exc)

    def _smtp_probe(self, mx_host: str, email: str) -> tuple[bool, int, str]:
        try:
            with smtplib.SMTP(timeout=self.smtp_timeout) as smtp:
                smtp.connect(mx_host, 25)
                smtp.ehlo_or_helo_if_needed()
                code, msg = smtp.mail(self.smtp_from)
                if code != 250:
                    return False, code, msg.decode(errors="replace")
                code, msg = smtp.rcpt(email)
                smtp.rset()
                msg_str = (
                    msg.decode(errors="replace") if isinstance(msg, bytes) else str(msg)
                )
                return code == 250, code, msg_str
        except smtplib.SMTPConnectError as e:
            return False, 0, f"connect_error: {e}"
        except smtplib.SMTPServerDisconnected:
            return False, 0, "server_disconnected"
        except smtplib.SMTPException as e:
            return False, 0, str(e)
        except (socket.timeout, TimeoutError):
            return False, 0, "timeout"
        except OSError as e:
            return False, 0, str(e)

    def _check_smtp(self, result: VerificationResult) -> None:

        # Rate limit per domain (critical)
        if not allow(result.domain):
            result.smtp_reachable = False
            result.status = "unknown"
            result.sub_status = "rate_limited"
            result.error = "smtp_rate_limited"
            logger.warning("SMTP rate limited for domain %s", result.domain)
            return

        # Try only top 2 MX records (safe)
        for mx in result.mx_records[:2]:
            logger.debug("Probing SMTP for %s on MX %s", result.email, mx)

            for attempt in range(self.retry_smtp + 1):
                # Random delay (avoid detection)
                time.sleep(random.uniform(0.5, 1.5))

                ok, code, msg = self._smtp_probe(mx, result.email)
                logger.debug(
                    "SMTP response for %s: code %d, msg %s", result.email, code, msg
                )

                result.smtp_response_code = code
                result.smtp_response_message = msg[:120] if msg else ""

                # Success
                if ok or code in (250, 251):
                    result.smtp_reachable = True
                    logger.debug("SMTP success for %s", result.email)
                    return

                # Hard failure (mailbox doesn't exist)
                if 550 <= code < 560:
                    result.smtp_reachable = False
                    logger.debug(
                        "SMTP hard failure for %s: code %d", result.email, code
                    )
                    return

                # Soft failure → retry with backoff
                if attempt < self.retry_smtp:
                    time.sleep(1.5 * (attempt + 1))

        # Final fallback
        result.smtp_reachable = (
            result.smtp_response_code in (250, 251)
            if result.smtp_response_code
            else False
        )

    def _detect_catch_all(self, result: VerificationResult) -> None:
        random_local = "".join(
            random.choices(string.ascii_lowercase + string.digits, k=20)
        )
        fake_email = f"{random_local}@{result.domain}"
        for mx in result.mx_records[:1]:
            ok, _, _ = self._smtp_probe(mx, fake_email)
            if ok:
                result.catch_all = True
                return

    def _check_role(self, result: VerificationResult) -> None:
        prefix = result.local_part.split("+")[0].split(".")[0]
        result.is_role_address = prefix in ROLE_PREFIXES

    def _check_reputation(self, result: VerificationResult) -> None:
        result.is_reputable_domain = result.domain in REPUTABLE_DOMAINS

    def _compute_score_and_status(self, result: VerificationResult) -> None:
        score = 0.0

        if result.is_valid_format:
            score += 15
        if result.mx_found:
            score += 25
        if result.smtp_reachable:
            score += 35
        if result.is_reputable_domain:
            score += 10
        if result.is_disposable:
            score -= 30
        if result.is_role_address:
            score -= 8
        if result.catch_all:
            score -= 15

        code = result.smtp_response_code or 0
        if code in range(550, 560):
            score -= 40
        if not result.mx_found:
            score -= 20

        result.confidence_score = round(max(0.0, min(100.0, score)), 1)

        if not result.is_valid_format:
            result.status, result.sub_status = "invalid", "bad_syntax"
        elif not result.mx_found:
            result.status, result.sub_status = "invalid", "no_mx_records"
        elif result.is_disposable:
            result.status = "risky" if result.smtp_reachable else "invalid"
            result.sub_status = "disposable"
        elif result.smtp_reachable and not result.catch_all:
            result.status = "valid"
            result.sub_status = (
                "role_address" if result.is_role_address else "inbox_verified"
            )
        elif result.smtp_reachable and result.catch_all:
            result.status, result.sub_status = "risky", "catch_all"
        elif code in range(550, 560):
            result.status, result.sub_status = "invalid", "mailbox_not_found"
        elif result.mx_found and not result.smtp_reachable:
            result.status, result.sub_status = "unknown", "smtp_unreachable"
        else:
            result.status, result.sub_status = "unknown", "unverified"
