"""Celery application for background assessments (Redis broker).

Install the `worker` extra and run:
    celery -A legal_checker.worker.celery_app worker --loglevel=INFO
    celery -A legal_checker.worker.celery_app beat   # run exactly one dedicated replica
"""

from celery import Celery
from celery.signals import after_setup_logger, worker_process_shutdown

from legal_checker.core.config import Settings
from legal_checker.core.logging import configure_logging
from legal_checker.core.postgres import close_all_pools
from legal_checker.worker.config import build_celery_config

settings = Settings.from_env()

app = Celery(
    "legal_checker",
    broker=settings.redis_url,
    include=[
        "legal_checker.worker.tasks.analysis_tasks",
        "legal_checker.worker.tasks.notification_tasks",
    ],
)
app.conf.update(**build_celery_config(settings.redis_url))


@after_setup_logger.connect
def setup_worker_logging(**_):
    configure_logging()


@worker_process_shutdown.connect
def shutdown_worker_pools(**_):
    close_all_pools()
