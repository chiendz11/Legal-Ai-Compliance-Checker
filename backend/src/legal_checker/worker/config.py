"""Pure Celery configuration helpers (importable without the optional `worker` extra)."""

import os
import ssl
from typing import Any


def build_celery_config(redis_url: str) -> dict[str, Any]:
    conf: dict[str, Any] = {
        "task_serializer": "json",
        "accept_content": ["json"],
        "task_ignore_result": True,  # PostgreSQL is the authoritative run/result store.
        "broker_transport_options": {"visibility_timeout": 7200},
        "task_acks_late": True,  # a crashed worker's job returns to the queue
        "task_reject_on_worker_lost": True,
        "worker_prefetch_multiplier": 1,
        "task_default_queue": "assessments",
        "broker_connection_retry_on_startup": True,
        "worker_max_tasks_per_child": max(1, int(os.getenv("CELERY_MAX_TASKS_PER_CHILD", "30"))),
        "task_soft_time_limit": max(60, int(os.getenv("CELERY_TASK_SOFT_TIME_LIMIT", "3300"))),
        "task_time_limit": max(60, int(os.getenv("CELERY_TASK_TIME_LIMIT", "3600"))),
        "worker_cancel_long_running_tasks_on_connection_loss": True,
        "beat_schedule": {
            "recover-lost-runs": {
                "task": "legal_checker.recover_runs",
                "schedule": float(os.getenv("RUN_RECOVERY_INTERVAL_SECONDS", "60")),
            }
        },
    }
    if redis_url.startswith("rediss://"):
        conf["broker_use_ssl"] = {"ssl_cert_reqs": ssl.CERT_REQUIRED}
    return conf
