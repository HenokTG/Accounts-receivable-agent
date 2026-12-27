"""Builds the web application: the API, the schedule and the built web app, in one process."""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from threading import Thread

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from receivables.api.auth import Auth
from receivables.api.deps import Presence
from receivables.api.routes import demo, owner, public
from receivables.api.schedule import Schedule
from receivables.application.decisions import CaseMoved
from receivables.application.health import Shift
from receivables.application.owner import use_agency_name
from receivables.application.ports import ServiceRefused, ServiceUnavailable
from receivables.application.services import NotFound, Services
from receivables.bootstrap import build_services
from receivables.config import Settings
from receivables.domain.desk import NotPossible

log = logging.getLogger(__name__)

_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


def create_app(settings: Settings | None = None, services: Services | None = None) -> FastAPI:
    settings = settings or Settings()
    services = services or build_services(settings)
    presence, run_every = Presence(), timedelta(minutes=settings.run_every_minutes)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        schedule = Schedule(services, run_every, presence)
        schedule.start()
        Thread(target=use_agency_name, args=(services,), daemon=True).start()
        yield
        schedule.stop()
        services.engine.dispose()

    app = FastAPI(
        title="Receivables agent",
        lifespan=lifespan,
        generate_unique_id_function=_operation_name,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    app.state.services = services
    app.state.auth = Auth(settings)
    app.state.presence = presence
    app.state.shift = Shift(run_every, services.real_now())
    for routes in (public, owner, demo):
        app.include_router(routes.router)
    _add_error_answers(app)

    @app.middleware("http")
    async def safe_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        if not request.url.path.startswith("/api/docs"):
            response.headers.update(_HEADERS)
        return response

    @app.get("/healthz")
    def health() -> dict[str, str]:
        with services.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return {"status": "ok"}

    if settings.web_dir.is_dir():
        _serve_web(app, settings.web_dir)
    return app


def _operation_name(route: APIRoute) -> str:
    return route.name


def _add_error_answers(app: FastAPI) -> None:
    def answer(status_code: int, say: Callable[[Exception], str]) -> Callable[..., JSONResponse]:
        def handler(_: Request, error: Exception) -> JSONResponse:
            return JSONResponse({"detail": say(error)}, status_code=status_code)

        return handler

    app.add_exception_handler(NotFound, answer(404, lambda _: "That doesn’t exist."))
    app.add_exception_handler(NotPossible, answer(422, str))
    app.add_exception_handler(
        CaseMoved, answer(409, lambda _: "Something has just changed here, so please look again.")
    )
    app.add_exception_handler(ServiceUnavailable, answer(503, lambda e: f"{e}. Try again soon."))
    app.add_exception_handler(ServiceRefused, answer(502, lambda e: f"{e}."))


def _serve_web(app: FastAPI, web: Path) -> None:
    app.mount("/assets", StaticFiles(directory=web / "assets"), name="assets")
    files = {path.name: path for path in web.iterdir() if path.is_file()}

    @app.get("/{path:path}", include_in_schema=False)
    def page(path: str) -> FileResponse:
        """Every other address is a screen of the web app, which does its own routing."""
        if path.startswith("api/"):
            raise HTTPException(404, "That doesn’t exist.")
        found = files.get(path, web / "index.html")
        return FileResponse(found, headers={"Cache-Control": "no-cache"})
