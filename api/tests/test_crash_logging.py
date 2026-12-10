"""A crash must be traceable: its log line and its 500 answer carry the same request id."""

import json
import logging
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response

from app.core.logging import JsonFormatter, configure_logging


class JsonLines(logging.Handler):
    """Keeps every log line, formatted as in production."""

    def __init__(self) -> None:
        super().__init__()
        self.setFormatter(JsonFormatter())
        self.lines: list[dict[str, object]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(json.loads(self.format(record)))


@pytest.fixture
def logs(app: FastAPI) -> Iterator[JsonLines]:
    handler = JsonLines()
    root = logging.getLogger()
    root.addHandler(handler)
    yield handler
    root.removeHandler(handler)


@pytest.fixture
def crashing_app(app: FastAPI) -> FastAPI:
    @app.get("/crash")
    async def crash() -> None:
        raise RuntimeError("boom")

    return app


async def _get(app: FastAPI, path: str, **headers: str) -> Response:
    # raise_app_exceptions=False: behave like a real server, which never sees
    # the error if the API answered it.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, headers=headers)


async def test_a_crash_answers_500_with_the_request_id(crashing_app: FastAPI) -> None:
    response = await _get(crashing_app, "/crash")

    assert response.status_code == 500
    body = response.json()
    assert body["code"] == "server.error"
    assert len(response.headers["x-request-id"]) == 32
    assert body["request_id"] == response.headers["x-request-id"]


async def test_the_crash_log_carries_the_request_id(crashing_app: FastAPI, logs: JsonLines) -> None:
    response = await _get(crashing_app, "/crash", **{"x-request-id": "trace-me-1"})

    assert response.headers["x-request-id"] == "trace-me-1"
    crashes = [line for line in logs.lines if line["message"] == "unhandled error"]
    assert len(crashes) == 1, "the crash is logged exactly once"
    assert crashes[0]["severity"] == "ERROR"
    assert crashes[0]["request_id"] == "trace-me-1"
    assert "RuntimeError: boom" in str(crashes[0]["exception"])
    requests = [line for line in logs.lines if line["message"] == "request"]
    assert requests[-1]["request_id"] == "trace-me-1"
    assert requests[-1]["status"] == 500


async def test_a_crash_does_not_reach_the_server(crashing_app: FastAPI) -> None:
    # If the error escaped, uvicorn would print the trace again as plain text.
    transport = ASGITransport(app=crashing_app, raise_app_exceptions=True)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/crash")

    assert response.status_code == 500


def test_uvicorn_logs_go_through_the_json_handler() -> None:
    # As uvicorn leaves them before it loads the app: its own plain-text handler.
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers = [logging.StreamHandler()]
    logging.getLogger("uvicorn").propagate = False

    configure_logging("INFO")

    for name in ("uvicorn", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(name)
        assert uvicorn_logger.handlers == []
        assert uvicorn_logger.propagate is True
