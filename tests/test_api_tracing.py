"""HTTP-спан http.request продолжает входящую трассу и отдаёт её worker'у."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from api.config import Settings
from api.main import create_app
from observability import tracing

pytest.importorskip("opentelemetry.sdk.trace")

from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402

TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
TRACEPARENT = f"00-{TRACE_ID}-b7ad6b7169203331-01"


@pytest.fixture
def exporter(monkeypatch):
    memory = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(memory))
    monkeypatch.setattr(tracing, "_TRACER", provider.get_tracer("test"))
    return memory


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        dev_mode=True,
        encryption_key=Fernet.generate_key().decode(),
        internal_key="internal-service-key",
    )
    with TestClient(create_app(settings), headers={"X-Nemo-Client": "1"}) as client:
        yield client


def _spans(exporter, name):
    return [item for item in exporter.get_finished_spans() if item.name == name]


def test_request_span_continues_incoming_trace(client, exporter):
    response = client.post(
        "/api/v1/auth/register",
        json={"username": "tracer", "password": "a-valid-password-123"},
        headers={"traceparent": TRACEPARENT},
    )
    assert response.status_code == 201
    (span,) = _spans(exporter, "http.request")
    assert f"{span.context.trace_id:032x}" == TRACE_ID
    assert f"{span.parent.span_id:016x}" == "b7ad6b7169203331"
    assert span.attributes["http.route"] == "/api/v1/auth/register"
    assert span.attributes["http.status_code"] == 201


def test_request_without_header_gets_new_trace(client, exporter):
    client.get("/api/v1/me")
    (span,) = _spans(exporter, "http.request")
    assert span.parent is None


def test_health_checks_are_not_traced(client, exporter):
    assert client.get("/api/v1/health").status_code == 200
    assert _spans(exporter, "http.request") == []
