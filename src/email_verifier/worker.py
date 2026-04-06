from celery import Celery
import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)

celery_app = Celery(
    "email_verifier",
    broker="redis://redis:6379/0",
    backend="redis://redis:6379/1",
    include=["email_verifier.tasks"]
)

celery_app.conf.update(
    worker_concurrency=2,   # limit concurrency
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
)