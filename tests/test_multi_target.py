"""Integration-style tests for multi-target setup, fan-out, and isolation."""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]


def _load_pkg():
    pkg_name = "custom_components.sift"
    pkg = type(sys)(pkg_name)
    pkg.__path__ = [str(ROOT / "custom_components" / "sift")]
    sys.modules.setdefault("custom_components", type(sys)("custom_components"))
    sys.modules["custom_components"].__path__ = [str(ROOT / "custom_components")]
    sys.modules[pkg_name] = pkg

    for name in (
        "const",
        "channels",
        "schemas",
        "ingest",
        "attributes",
        "targets",
        "http",
        "logging_forward",
        "binary_sensor",
        "sensor",
        "__init__",
    ):
        file_name = "__init__.py" if name == "__init__" else f"{name}.py"
        mod_name = pkg_name if name == "__init__" else f"{pkg_name}.{name}"
        path = ROOT / "custom_components" / "sift" / file_name
        spec = importlib.util.spec_from_file_location(mod_name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        assert spec.loader
        spec.loader.exec_module(mod)
        if name != "__init__":
            setattr(pkg, name, mod)
    return sys.modules[pkg_name]


sift = _load_pkg()
CONFIG_SCHEMA = sys.modules["custom_components.sift.schemas"].CONFIG_SCHEMA
DOMAIN = sys.modules["custom_components.sift.const"].DOMAIN


class FakeBus:
    """Minimal event bus for async_setup tests."""

    def __init__(self) -> None:
        self._listeners: dict[str, list] = {}

    def async_listen(self, event_type: str, callback):
        self._listeners.setdefault(event_type, []).append(callback)

        def _unsub() -> None:
            listeners = self._listeners.get(event_type, [])
            if callback in listeners:
                listeners.remove(callback)

        return _unsub

    def async_listen_once(self, event_type: str, callback):
        return self.async_listen(event_type, callback)

    def fire(self, event_type: str, data: dict) -> None:
        event = SimpleNamespace(data=data)
        for callback in list(self._listeners.get(event_type, [])):
            result = callback(event)
            if asyncio.iscoroutine(result):
                asyncio.create_task(result)


class FakeHass:
    """Minimal Home Assistant stand-in."""

    def __init__(self) -> None:
        self.data: dict = {}
        self.bus = FakeBus()
        self.loop = asyncio.get_running_loop()
        self._tasks: list[asyncio.Task] = []

    def async_create_task(self, coro):
        task = asyncio.create_task(coro)
        self._tasks.append(task)
        return task


async def _start_ingest_server(received: list, *, delay: float = 0.0, status: int = 200):
    async def handler(request: web.Request) -> web.Response:
        if delay:
            await asyncio.sleep(delay)
        body = await request.json()
        received.append(body)
        return web.Response(status=status, text="ok" if status == 200 else "nope")

    app = web.Application()
    app.router.add_post("/api/v2/ingest", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    sockets = site._server.sockets  # type: ignore[union-attr]
    port = sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}/api/v2/ingest"


async def _stop_setup(hass: FakeHass) -> None:
    stop_callbacks = list(hass.bus._listeners.get("homeassistant_stop", []))
    for callback in stop_callbacks:
        result = callback(SimpleNamespace(data={}))
        if asyncio.iscoroutine(result):
            await result
    for task in hass._tasks:
        if not task.done():
            task.cancel()
    workers = (hass.data.get(DOMAIN) or {}).get("workers") or []
    sessions = (hass.data.get(DOMAIN) or {}).get("sessions") or []
    for worker in workers:
        if worker._task is not None:
            await worker.stop()
    for session in sessions:
        if not session.closed:
            await session.close()


def _state(entity_id: str, state: str, attributes: dict | None = None):
    return SimpleNamespace(
        entity_id=entity_id,
        state=state,
        attributes=attributes or {},
    )


@pytest.mark.asyncio
async def test_legacy_setup_keeps_single_worker_and_stats() -> None:
    received: list = []
    runner, uri = await _start_ingest_server(received)
    hass = FakeHass()
    config = CONFIG_SCHEMA(
        {
            DOMAIN: {
                "api_uri": uri,
                "api_key": "legacy-secret",
                "asset": "home",
                "flush_interval": 0.05,
            }
        }
    )
    try:
        assert await sift.async_setup(hass, config) is True
        data = hass.data[DOMAIN]
        assert data["multi_target"] is False
        assert data["stats"] is data["targets"]["default"]["stats"]
        assert data["worker"] is data["targets"]["default"]["worker"]

        hass.bus.fire(
            "state_changed",
            {"new_state": _state("sensor.temp", "21.5")},
        )
        await asyncio.sleep(0.2)
        assert received
        assert received[0]["asset_name"] == "home"
        channels = [
            value["channel"]
            for block in received[0]["data"]
            for value in block["values"]
        ]
        assert "sensor.temp" in channels
    finally:
        await _stop_setup(hass)
        await runner.cleanup()


@pytest.mark.asyncio
async def test_multi_target_fanout_and_channel_map_override() -> None:
    local_rx: list = []
    dev_rx: list = []
    local_runner, local_uri = await _start_ingest_server(local_rx)
    dev_runner, dev_uri = await _start_ingest_server(dev_rx)
    hass = FakeHass()
    config = CONFIG_SCHEMA(
        {
            DOMAIN: {
                "flush_interval": 0.05,
                "channel_map": {"sensor.temp": "home.temp"},
                "targets": {
                    "local": {
                        "api_uri": local_uri,
                        "api_key": "local-secret",
                        "asset": "home_local",
                        "channel_map": {"sensor.temp": "local.temp"},
                    },
                    "dev": {
                        "api_uri": dev_uri,
                        "api_key": "dev-secret",
                        "asset": "home_dev",
                    },
                },
            }
        }
    )
    try:
        assert await sift.async_setup(hass, config) is True
        data = hass.data[DOMAIN]
        assert data["multi_target"] is True
        assert set(data["targets"]) == {"local", "dev"}
        assert "stats" not in data

        hass.bus.fire(
            "state_changed",
            {"new_state": _state("sensor.temp", "19.0")},
        )
        await asyncio.sleep(0.25)
        assert local_rx and dev_rx
        local_channels = [
            value["channel"]
            for block in local_rx[0]["data"]
            for value in block["values"]
        ]
        dev_channels = [
            value["channel"]
            for block in dev_rx[0]["data"]
            for value in block["values"]
        ]
        assert local_rx[0]["asset_name"] == "home_local"
        assert dev_rx[0]["asset_name"] == "home_dev"
        assert "local.temp" in local_channels
        assert "home.temp" in dev_channels
    finally:
        await _stop_setup(hass)
        await local_runner.cleanup()
        await dev_runner.cleanup()


@pytest.mark.asyncio
async def test_disabled_target_creates_no_worker() -> None:
    received: list = []
    runner, uri = await _start_ingest_server(received)
    hass = FakeHass()
    config = CONFIG_SCHEMA(
        {
            DOMAIN: {
                "targets": {
                    "local": {
                        "api_uri": uri,
                        "api_key": "k",
                        "asset": "home",
                    },
                    "dev": {
                        "enabled": False,
                        "api_uri": "http://127.0.0.1:9/api/v2/ingest",
                        "api_key": "k2",
                        "asset": "home",
                    },
                }
            }
        }
    )
    try:
        assert await sift.async_setup(hass, config) is True
        data = hass.data[DOMAIN]
        assert set(data["targets"]) == {"local"}
        assert len(data["workers"]) == 1
    finally:
        await _stop_setup(hass)
        await runner.cleanup()


@pytest.mark.asyncio
async def test_unreachable_target_does_not_block_healthy_target() -> None:
    healthy_rx: list = []
    healthy_runner, healthy_uri = await _start_ingest_server(healthy_rx)
    hass = FakeHass()
    config = CONFIG_SCHEMA(
        {
            DOMAIN: {
                "flush_interval": 0.05,
                "max_retries": 1,
                "backoff_base": 0.05,
                "backoff_max": 0.5,
                "targets": {
                    "healthy": {
                        "api_uri": healthy_uri,
                        "api_key": "ok",
                        "asset": "home",
                    },
                    "down": {
                        "api_uri": "http://127.0.0.1:1/api/v2/ingest",
                        "api_key": "bad",
                        "asset": "home",
                        "max_retries": 2,
                        "backoff_base": 0.2,
                        "backoff_max": 0.5,
                    },
                },
            }
        }
    )
    try:
        assert await sift.async_setup(hass, config) is True
        hass.bus.fire(
            "state_changed",
            {"new_state": _state("sensor.temp", "18.0")},
        )
        # Healthy target should succeed even while the other retries.
        for _ in range(20):
            if healthy_rx:
                break
            await asyncio.sleep(0.05)
        assert healthy_rx, "healthy target was blocked by unreachable target"
        down_stats = hass.data[DOMAIN]["targets"]["down"]["stats"]
        healthy_stats = hass.data[DOMAIN]["targets"]["healthy"]["stats"]
        assert healthy_stats["last_success"] is not None
        # Give the failing target time to record at least one failure.
        for _ in range(30):
            if down_stats["consecutive_failures"] or down_stats["last_error"]:
                break
            await asyncio.sleep(0.05)
        assert down_stats["last_success"] is None
        assert healthy_stats["consecutive_failures"] == 0
    finally:
        await _stop_setup(hass)
        await healthy_runner.cleanup()


@pytest.mark.asyncio
async def test_setup_logs_never_include_api_key(caplog: pytest.LogCaptureFixture) -> None:
    received: list = []
    runner, uri = await _start_ingest_server(received)
    hass = FakeHass()
    secret = "super-secret-api-key-value"
    config = CONFIG_SCHEMA(
        {
            DOMAIN: {
                "targets": {
                    "local": {
                        "api_uri": uri,
                        "api_key": secret,
                        "asset": "home",
                    }
                }
            }
        }
    )
    try:
        with caplog.at_level(logging.DEBUG):
            assert await sift.async_setup(hass, config) is True
        joined = "\n".join(record.getMessage() for record in caplog.records)
        assert secret not in joined
    finally:
        await _stop_setup(hass)
        await runner.cleanup()


@pytest.mark.asyncio
async def test_platform_entities_legacy_and_multi() -> None:
    binary_sensor = sys.modules["custom_components.sift.binary_sensor"]
    sensor = sys.modules["custom_components.sift.sensor"]

    legacy_hass = FakeHass()
    legacy_hass.data[DOMAIN] = {
        "multi_target": False,
        "stats": {
            "last_success": None,
            "consecutive_failures": 0,
            "dropped_points": 0,
            "queue_depth": 0,
            "auth_failed": False,
        },
        "health_stale_after": 300,
        "heartbeat_entity": binary_sensor.SiftHeartbeatBinarySensor(),
    }
    added_binary: list = []
    added_sensor: list = []
    await binary_sensor.async_setup_platform(
        legacy_hass, {}, added_binary.extend
    )
    await sensor.async_setup_platform(legacy_hass, {}, added_sensor.extend)
    binary_ids = [getattr(ent, "_attr_unique_id") for ent in added_binary]
    sensor_ids = [getattr(ent, "_attr_unique_id") for ent in added_sensor]
    assert "sift_ingest_ok" in binary_ids
    assert "sift_heartbeat" in binary_ids
    assert sensor_ids == [
        "sift_last_success",
        "sift_consecutive_failures",
        "sift_queue_depth",
        "sift_dropped_points",
    ]

    multi_hass = FakeHass()
    multi_hass.data[DOMAIN] = {
        "multi_target": True,
        "targets": {
            "local": {
                "stats": {
                    "last_success": None,
                    "consecutive_failures": 0,
                    "dropped_points": 0,
                    "queue_depth": 0,
                    "auth_failed": False,
                },
                "health_stale_after": 120,
            }
        },
        "heartbeat_entity": binary_sensor.SiftHeartbeatBinarySensor(),
    }
    added_binary = []
    added_sensor = []
    await binary_sensor.async_setup_platform(multi_hass, {}, added_binary.extend)
    await sensor.async_setup_platform(multi_hass, {}, added_sensor.extend)
    binary_ids = [getattr(ent, "_attr_unique_id") for ent in added_binary]
    sensor_ids = [getattr(ent, "_attr_unique_id") for ent in added_sensor]
    assert "sift_local_ingest_ok" in binary_ids
    assert "sift_heartbeat" in binary_ids
    assert "sift_ingest_ok" not in binary_ids
    assert sensor_ids == [
        "sift_local_last_success",
        "sift_local_consecutive_failures",
        "sift_local_queue_depth",
        "sift_local_dropped_points",
    ]


@pytest.mark.asyncio
async def test_log_handler_fans_out_to_all_workers() -> None:
    logging_forward = sys.modules["custom_components.sift.logging_forward"]
    worker_a = SimpleNamespace(points=[])
    worker_b = SimpleNamespace(points=[])
    worker_a.enqueue = worker_a.points.append
    worker_b.enqueue = worker_b.points.append

    handler = logging_forward.attach_log_handler(
        loop=asyncio.get_running_loop(),
        workers=[worker_a, worker_b],
        level_name="WARNING",
        loggers=["demo"],
        channel="homeassistant.log",
        max_message_length=200,
    )
    rec = logging.LogRecord(
        "demo.mod", logging.WARNING, __file__, 1, "fanout please", (), None
    )
    assert handler.filter(rec)
    handler.emit(rec)
    await asyncio.sleep(0)
    logging_forward.detach_log_handler(handler)
    assert len(worker_a.points) == 1
    assert len(worker_b.points) == 1
    assert worker_a.points[0].channel == "homeassistant.log"
