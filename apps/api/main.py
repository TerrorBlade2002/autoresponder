"""FastAPI app: health + (flag-gated) debug surface. Webhooks/leads APIs land in
later phases. The debug router is the test/debug interface and is only mounted
when DEBUG_ENDPOINTS_ENABLED is true.
"""
from __future__ import annotations

from fastapi import FastAPI
from shared.config import get_settings
from shared.logging import configure_logging

from .routes import health


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(level=settings.log_level, json=settings.log_json)

    app = FastAPI(title="MosaicAutoResponder", version="0.1.0")
    app.include_router(health.router)

    from .routes import leads, webhooks

    app.include_router(webhooks.router, prefix="/webhooks", tags=["webhooks"])
    app.include_router(leads.router)

    if settings.debug_endpoints_enabled:
        from .routes import debug

        app.include_router(debug.router, prefix="/debug", tags=["debug"])

    return app


app = create_app()
