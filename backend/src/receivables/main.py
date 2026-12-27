"""Start with: uvicorn receivables.main:create --factory"""

import logging

from fastapi import FastAPI

from receivables.api.app import create_app


def create() -> FastAPI:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    for noisy in (
        "httpx",
        "httpx2",
        "stripe",
        "google_genai",
    ):  # they log every request
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return create_app()
