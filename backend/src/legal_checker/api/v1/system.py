import ssl

import redis
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from legal_checker.core.postgres import connect_postgres

router = APIRouter()


@router.get("/health")
def health():
    return {"status": "ok", "schema_version": "v7.4.9"}


@router.get("/ready", include_in_schema=False)
def ready(request: Request):
    services = getattr(request.app.state, "services", None)
    settings = getattr(services, "settings", None)
    checks: dict[str, str] = {}
    ok = True

    database_url = getattr(settings, "database_url", None) if settings else None
    if database_url:
        try:
            with connect_postgres(database_url) as connection:
                connection.execute("SELECT 1").fetchone()
            checks["postgres"] = "ok"
        except Exception as error:
            checks["postgres"] = f"error: {type(error).__name__}"
            ok = False
    else:
        checks["postgres"] = "skipped"

    if settings and settings.assessment_queue == "celery":
        try:
            kwargs: dict[str, object] = {"socket_connect_timeout": 2, "socket_timeout": 2}
            if settings.redis_url.startswith("rediss://"):
                kwargs["ssl_cert_reqs"] = ssl.CERT_REQUIRED
            client = redis.Redis.from_url(settings.redis_url, **kwargs)
            try:
                client.ping()
            finally:
                client.close()
            checks["redis"] = "ok"
        except Exception as error:
            checks["redis"] = f"error: {type(error).__name__}"
            ok = False
    else:
        checks["redis"] = "skipped"

    status_code = 200 if ok else 503
    return JSONResponse(
        status_code=status_code,
        content={"status": "ready" if ok else "not_ready", "checks": checks},
    )
