import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.mark.parametrize("client_host", ["192.0.2.1", "2001:db8::1", "testclient"])
def test_non_loopback_clients_cannot_access_the_web_api(client_host):
    client = TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        client=(client_host, 50000),
    )

    response = client.post(
        "/api/products",
        json={},
        headers={"Origin": "http://127.0.0.1:8000"},
    )

    assert response.status_code == 403


def test_missing_client_address_is_rejected():
    async def request():
        transport = httpx.ASGITransport(app=app, client=None)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:8000",
        ) as client:
            return await client.get("/health")

    response = asyncio.run(request())

    assert response.status_code == 403


def test_remote_client_cannot_spoof_loopback_with_forwarded_for():
    client = TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        client=("192.0.2.1", 50000),
    )

    response = client.get(
        "/health",
        headers={"X-Forwarded-For": "127.0.0.1"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "The web panel is available only on this computer."


@pytest.mark.parametrize(
    ("header", "value"),
    [
        ("X-Forwarded-For", "127.0.0.1"),
        ("X-Forwarded-Host", "127.0.0.1:8000"),
        ("Forwarded", "for=127.0.0.1"),
    ],
)
def test_forwarded_headers_are_rejected(header, value):
    client = TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        client=("127.0.0.1", 50000),
    )

    response = client.get("/health", headers={header: value})

    assert response.status_code == 403


def test_invalid_host_is_rejected():
    client = TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        client=("127.0.0.1", 50000),
    )

    response = client.get("/health", headers={"Host": "attacker.example:8000"})

    assert response.status_code == 400


def test_duplicate_host_headers_are_rejected():
    client = TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        client=("127.0.0.1", 50000),
    )

    response = client.get(
        "/health",
        headers=[
            ("Host", "127.0.0.1:8000"),
            ("Host", "attacker.example:8000"),
        ],
    )

    assert response.status_code == 400


@pytest.mark.parametrize(
    "origin",
    ["http://attacker.example", "null", "http://localhost:8000"],
)
def test_invalid_or_mismatched_origins_are_rejected(origin):
    client = TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        client=("127.0.0.1", 50000),
    )

    response = client.post(
        "/api/products",
        json={},
        headers={"Origin": origin},
    )

    assert response.status_code == 403


def test_state_changing_request_without_origin_is_rejected():
    client = TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        client=("127.0.0.1", 50000),
    )

    response = client.post("/api/products", json={})

    assert response.status_code == 403


def test_duplicate_origin_headers_are_rejected():
    client = TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        client=("127.0.0.1", 50000),
    )

    response = client.post(
        "/api/products",
        json={},
        headers=[
            ("Origin", "http://127.0.0.1:8000"),
            ("Origin", "http://attacker.example"),
        ],
    )

    assert response.status_code == 403


def test_cross_site_fetch_metadata_is_rejected():
    client = TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        client=("127.0.0.1", 50000),
    )

    response = client.post(
        "/api/products",
        json={},
        headers={
            "Origin": "http://127.0.0.1:8000",
            "Sec-Fetch-Site": "cross-site",
        },
    )

    assert response.status_code == 403


def test_same_origin_browser_request_remains_usable(client):
    response = client.put("/api/language", json={"language": "en"})

    assert response.status_code == 200
    assert response.json() == {"language": "en"}
    cookie = response.headers["set-cookie"].casefold()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie


def test_localhost_same_origin_remains_usable(client):
    response = client.put(
        "/api/language",
        json={"language": "en"},
        headers={
            "Host": "localhost:8000",
            "Origin": "http://localhost:8000",
            "Sec-Fetch-Site": "same-origin",
        },
    )

    assert response.status_code == 200
