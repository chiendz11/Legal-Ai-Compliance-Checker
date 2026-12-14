"""FastAPI factory; business logic and repositories live in their owning modules."""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware

from legal_checker.api.dependencies import Services, build_services
from legal_checker.api.errors import install_error_handlers
from legal_checker.api.v1.router import router
from legal_checker.core.config import Settings
from legal_checker.core.logging import configure_logging
from legal_checker.core.metrics import install_metrics
from legal_checker.core.postgres import close_all_pools
from legal_checker.core.rate_limit import install_rate_limiter


@asynccontextmanager
async def _lifespan(_api: FastAPI):
    try:
        yield
    finally:
        close_all_pools()


def create_app(
    *,
    settings: Settings | None = None,
    services: Services | None = None,
):
    settings = settings if settings is not None else Settings.from_env()
    configure_logging()
    api = FastAPI(title="Legal AI Compliance Checker", version="0.1.0", lifespan=_lifespan)
    api.state.services = services if services is not None else build_services(settings)
    # Reports carry the full checklist and legal basis (≈13 MB JSON); gzip cuts that ~10×.
    api.add_middleware(GZipMiddleware, minimum_size=1024)
    api.include_router(router)
    install_error_handlers(api)
    install_rate_limiter(api, settings)
    install_metrics(api)
    return api
