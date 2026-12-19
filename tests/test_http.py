"""Tests for per-target TLS options and static hostname resolution."""

from __future__ import annotations

import importlib.util
import ssl
import sys
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]


def _load_http():
    pkg = type(sys)("custom_components.sift")
    pkg.__path__ = [str(ROOT / "custom_components" / "sift")]
    sys.modules.setdefault("custom_components", type(sys)("custom_components"))
    sys.modules["custom_components"].__path__ = [str(ROOT / "custom_components")]
    sys.modules["custom_components.sift"] = pkg
    path = ROOT / "custom_components" / "sift" / "http.py"
    spec = importlib.util.spec_from_file_location("custom_components.sift.http", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["custom_components.sift.http"] = mod
    assert spec.loader
    spec.loader.exec_module(mod)
    return mod


http = _load_http()


def _write_certs(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Create a CA and a server cert for api.sift.test."""
    ca_key = tmp_path / "ca.key"
    ca_pem = tmp_path / "ca.pem"
    server_key = tmp_path / "server.key"
    server_csr = tmp_path / "server.csr"
    server_pem = tmp_path / "server.pem"
    ext = tmp_path / "san.ext"
    ext.write_text(
        "subjectAltName=DNS:api.sift.test,IP:127.0.0.1\n", encoding="utf-8"
    )

    import subprocess

    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(ca_key),
            "-out",
            str(ca_pem),
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=Test CA",
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "openssl",
            "req",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(server_key),
            "-out",
            str(server_csr),
            "-nodes",
            "-subj",
            "/CN=api.sift.test",
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "openssl",
            "x509",
            "-req",
            "-in",
            str(server_csr),
            "-CA",
            str(ca_pem),
            "-CAkey",
            str(ca_key),
            "-CAcreateserial",
            "-out",
            str(server_pem),
            "-days",
            "1",
            "-extfile",
            str(ext),
        ],
        check=True,
        capture_output=True,
    )
    return ca_pem, server_pem, server_key


@pytest.mark.asyncio
async def test_static_resolver_preserves_hostname() -> None:
    resolver = http.StaticHostResolver("api.sift.test", "192.168.50.185")
    results = await resolver.resolve("api.sift.test", 8443)
    assert len(results) == 1
    assert results[0]["hostname"] == "api.sift.test"
    assert results[0]["host"] == "192.168.50.185"
    assert results[0]["port"] == 8443
    await resolver.close()


def test_build_ssl_option_verify_false() -> None:
    assert http.build_ssl_option(verify_ssl=False, tls_ca_file=None) is False


def test_build_ssl_option_missing_ca(tmp_path: Path) -> None:
    missing = tmp_path / "missing.pem"
    with pytest.raises(FileNotFoundError):
        http.build_ssl_option(verify_ssl=True, tls_ca_file=str(missing))


def test_build_ssl_option_loads_ca(tmp_path: Path) -> None:
    ca_pem, _server_pem, _server_key = _write_certs(tmp_path)
    ctx = http.build_ssl_option(verify_ssl=True, tls_ca_file=str(ca_pem))
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED


@pytest.mark.asyncio
async def test_resolve_ip_routes_tcp_and_keeps_host_header() -> None:
    seen: dict[str, str] = {}

    async def handler(request: web.Request) -> web.Response:
        seen["host"] = request.headers.get("Host", "")
        seen["peer"] = request.remote or ""
        return web.Response(text="ok")

    app = web.Application()
    app.router.add_post("/api/v2/ingest", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    sockets = site._server.sockets  # type: ignore[union-attr]
    port = sockets[0].getsockname()[1]

    session = http.create_client_session(
        api_uri=f"http://sift.test:{port}/api/v2/ingest",
        resolve_ip="127.0.0.1",
        timeout=aiohttp.ClientTimeout(total=5),
    )
    try:
        async with session.post(f"http://sift.test:{port}/api/v2/ingest") as resp:
            assert resp.status == 200
            assert await resp.text() == "ok"
    finally:
        await session.close()
        await runner.cleanup()

    assert seen["host"].startswith("sift.test")
    assert seen["peer"] == "127.0.0.1"


@pytest.mark.asyncio
async def test_tls_ca_file_and_verify_ssl(tmp_path: Path) -> None:
    ca_pem, server_pem, server_key = _write_certs(tmp_path)

    async def handler(_request: web.Request) -> web.Response:
        return web.Response(text="secure")

    ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_ctx.load_cert_chain(str(server_pem), str(server_key))

    app = web.Application()
    app.router.add_post("/api/v2/ingest", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=ssl_ctx)
    await site.start()
    sockets = site._server.sockets  # type: ignore[union-attr]
    port = sockets[0].getsockname()[1]
    url = f"https://api.sift.test:{port}/api/v2/ingest"

    trusted = http.create_client_session(
        api_uri=url,
        verify_ssl=True,
        tls_ca_file=str(ca_pem),
        resolve_ip="127.0.0.1",
        timeout=aiohttp.ClientTimeout(total=5),
    )
    try:
        async with trusted.post(url) as resp:
            assert resp.status == 200
            assert await resp.text() == "secure"
    finally:
        await trusted.close()

    untrusted = http.create_client_session(
        api_uri=url,
        verify_ssl=True,
        resolve_ip="127.0.0.1",
        timeout=aiohttp.ClientTimeout(total=5),
    )
    try:
        with pytest.raises(aiohttp.ClientConnectorCertificateError):
            async with untrusted.post(url) as resp:
                await resp.text()
    finally:
        await untrusted.close()

    insecure = http.create_client_session(
        api_uri=url,
        verify_ssl=False,
        resolve_ip="127.0.0.1",
        timeout=aiohttp.ClientTimeout(total=5),
    )
    try:
        async with insecure.post(url) as resp:
            assert resp.status == 200
            assert await resp.text() == "secure"
    finally:
        await insecure.close()
        await runner.cleanup()
