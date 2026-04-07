from .worker import celery_app
from .verifier import EmailVerifier
import logging

logger = logging.getLogger(__name__)

verifier = EmailVerifier()


@celery_app.task(bind=True, rate_limit="20/m")  # CRITICAL
def verify_email_task(self, email: str):
    logger.info("Starting verification task for email: %s", email)
    try:
        result = verifier.verify(email)
        logger.info(
            "Completed verification for email: %s, status: %s", email, result.status
        )
        return result.__dict__
    except Exception as e:
        logger.error("Error verifying email %s: %s", email, str(e))
        raise
