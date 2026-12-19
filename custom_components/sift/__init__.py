"""Sift custom component for Home Assistant.

Ingests Home Assistant state changes into Sift (https://www.siftstack.com)
via schemaless REST, using a shared ClientSession, bounded queue, and batched
POSTs with retry/backoff. Optionally forwards selected log lines as a string
channel, exposes health diagnostics, can emit a heartbeat canary, and can
optionally forward selected entity attributes as extra channels,
and optionally rename entity channels via ``channel_map``.

v0.6+ can fan the same Home Assistant events out to multiple named Sift
targets, each with its own session, queue, worker, and optional TLS/DNS
overrides.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP,
    EVENT_STATE_CHANGED,
    Platform,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import discovery
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .attributes import AttributeAllowlist
from .channels import resolve_sift_channel
from .binary_sensor import SiftHeartbeatBinarySensor
from .const import (
    CONF_API_KEY,
    CONF_API_URI,
    CONF_ASSET,
    CONF_CHANNEL_MAP,
    CONF_FILTER,
    CONF_FORWARD_ATTRIBUTES,
    CONF_FORWARD_LOGS,
    CONF_HEALTH_STALE_AFTER,
    CONF_HEARTBEAT,
    CONF_HEARTBEAT_ENABLED,
    CONF_HEARTBEAT_INTERVAL,
    CONF_LOGS_CHANNEL,
    CONF_LOGS_ENABLED,
    CONF_LOGS_LEVEL,
    CONF_LOGS_LOGGERS,
    CONF_LOGS_MAX_LENGTH,
    DATA_HEARTBEAT_ENTITY,
    DATA_LOG_HANDLER,
    DATA_MULTI_TARGET,
    DATA_SESSION,
    DATA_SESSIONS,
    DATA_STATS,
    DATA_TARGETS,
    DATA_UNSUB,
    DATA_UNSUB_HEARTBEAT,
    DATA_WORKER,
    DATA_WORKERS,
    DEFAULT_HEARTBEAT_ENABLED,
    DEFAULT_HEARTBEAT_INTERVAL,
    DEFAULT_LOGS_CHANNEL,
    DEFAULT_LOGS_ENABLED,
    DEFAULT_LOGS_LEVEL,
    DEFAULT_LOGS_MAX_LENGTH,
    DOMAIN,
    HEARTBEAT_ENTITY_ID,
)
from .http import create_client_session
from .ingest import IngestPoint, IngestWorker, empty_stats
from .logging_forward import attach_log_handler, detach_log_handler
from .schemas import CONFIG_SCHEMA, STATE_VALUE_SCHEMA
from .targets import resolve_targets

_LOGGER = logging.getLogger(__name__)

__all__ = ["CONFIG_SCHEMA", "async_setup"]


def _enqueue_state_for_target(
    target_runtime: dict[str, Any],
    new_state: State,
    timestamp: str,
) -> None:
    """Apply one target's filter/map/attributes and enqueue matching points."""
    worker: IngestWorker = target_runtime[DATA_WORKER]
    entity_filter = target_runtime[CONF_FILTER]
    channel_map = target_runtime[CONF_CHANNEL_MAP]
    attr_allowlist: AttributeAllowlist = target_runtime[CONF_FORWARD_ATTRIBUTES]

    if not entity_filter(new_state.entity_id):
        return

    try:
        value = STATE_VALUE_SCHEMA(new_state.state)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Skipping un-coercible state for %s", new_state.entity_id)
    else:
        worker.enqueue(
            IngestPoint(
                timestamp=timestamp,
                channel=resolve_sift_channel(
                    new_state.entity_id, channel_map=channel_map
                ),
                value=value,
            )
        )

    if attr_allowlist:
        for point in attr_allowlist.points_for(
            entity_id=new_state.entity_id,
            attributes=new_state.attributes,
            timestamp=timestamp,
            channel_map=channel_map,
        ):
            worker.enqueue(point)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Sift component."""
    conf = config[DOMAIN]

    try:
        multi_target, resolved = resolve_targets(conf)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.error("Sift config is invalid: %s", exc)
        return False

    enabled_targets = [target for target in resolved if target.enabled]
    if not enabled_targets:
        _LOGGER.warning("Sift has no enabled targets; ingest is idle")

    heartbeat: SiftHeartbeatBinarySensor | None = None
    hb_conf = conf.get(CONF_HEARTBEAT) or {}
    if hb_conf.get(CONF_HEARTBEAT_ENABLED, DEFAULT_HEARTBEAT_ENABLED):
        heartbeat = SiftHeartbeatBinarySensor()

    runtime_targets: dict[str, dict[str, Any]] = {}
    sessions: list[Any] = []
    workers: list[IngestWorker] = []

    for target in enabled_targets:
        try:
            session = create_client_session(
                api_uri=target.api_uri,
                verify_ssl=target.verify_ssl,
                tls_ca_file=target.tls_ca_file,
                resolve_ip=target.resolve_ip,
            )
        except (FileNotFoundError, ValueError, OSError) as exc:
            _LOGGER.error(
                "Sift target %s failed to create HTTP session: %s",
                target.label,
                exc,
            )
            for started in workers:
                await started.stop()
            for opened in sessions:
                if not opened.closed:
                    await opened.close()
            return False

        stats = empty_stats()
        worker = IngestWorker(
            session=session,
            api_uri=target.api_uri,
            api_key=target.api_key,
            asset=target.asset,
            stats=stats,
            flush_interval=target.flush_interval,
            max_batch_points=target.max_batch_points,
            queue_maxsize=target.queue_maxsize,
            max_retries=target.max_retries,
            backoff_base=target.backoff_base,
            backoff_max=target.backoff_max,
            target_name=target.name,
        )
        await worker.start()
        sessions.append(session)
        workers.append(worker)

        key = target.name or "default"
        runtime_targets[key] = {
            "name": target.name,
            CONF_API_URI: target.api_uri,
            CONF_ASSET: target.asset,
            CONF_FILTER: target.entity_filter,
            CONF_FORWARD_ATTRIBUTES: target.attr_allowlist,
            CONF_CHANNEL_MAP: target.channel_map,
            CONF_HEALTH_STALE_AFTER: target.health_stale_after,
            DATA_SESSION: session,
            DATA_WORKER: worker,
            DATA_STATS: stats,
        }
        _LOGGER.info(
            "Sift target %s ready for asset %s (flush=%.2fs, batch=%s, queue=%s, stale=%ss)",
            target.label,
            target.asset,
            target.flush_interval,
            target.max_batch_points,
            target.queue_maxsize,
            target.health_stale_after,
        )

    hass.data[DOMAIN] = {
        DATA_MULTI_TARGET: multi_target,
        DATA_TARGETS: runtime_targets,
        DATA_SESSIONS: sessions,
        DATA_WORKERS: workers,
        DATA_LOG_HANDLER: None,
        DATA_HEARTBEAT_ENTITY: heartbeat,
        DATA_UNSUB_HEARTBEAT: None,
        CONF_HEARTBEAT: hb_conf,
    }

    # Preserve legacy hass.data keys so existing single-target tooling still works.
    if not multi_target and runtime_targets:
        legacy = next(iter(runtime_targets.values()))
        hass.data[DOMAIN].update(
            {
                CONF_API_URI: legacy[CONF_API_URI],
                CONF_ASSET: legacy[CONF_ASSET],
                CONF_FILTER: legacy[CONF_FILTER],
                CONF_FORWARD_ATTRIBUTES: legacy[CONF_FORWARD_ATTRIBUTES],
                CONF_CHANNEL_MAP: legacy[CONF_CHANNEL_MAP],
                CONF_HEALTH_STALE_AFTER: legacy[CONF_HEALTH_STALE_AFTER],
                DATA_SESSION: legacy[DATA_SESSION],
                DATA_WORKER: legacy[DATA_WORKER],
                DATA_STATS: legacy[DATA_STATS],
            }
        )
        # Keep api_key out of logs; retain it in hass.data for legacy readers.
        legacy_target = enabled_targets[0]
        hass.data[DOMAIN][CONF_API_KEY] = legacy_target.api_key

    logs_conf = conf.get(CONF_FORWARD_LOGS) or {}
    if workers and logs_conf.get(CONF_LOGS_ENABLED, DEFAULT_LOGS_ENABLED):
        handler = attach_log_handler(
            loop=hass.loop,
            workers=workers,
            level_name=logs_conf.get(CONF_LOGS_LEVEL, DEFAULT_LOGS_LEVEL),
            loggers=logs_conf.get(CONF_LOGS_LOGGERS, []),
            channel=logs_conf.get(CONF_LOGS_CHANNEL, DEFAULT_LOGS_CHANNEL),
            max_message_length=logs_conf.get(
                CONF_LOGS_MAX_LENGTH, DEFAULT_LOGS_MAX_LENGTH
            ),
        )
        hass.data[DOMAIN][DATA_LOG_HANDLER] = handler
        _LOGGER.info(
            "Sift log forwarding enabled → channel %s (level=%s, targets=%s)",
            logs_conf.get(CONF_LOGS_CHANNEL, DEFAULT_LOGS_CHANNEL),
            logs_conf.get(CONF_LOGS_LEVEL, DEFAULT_LOGS_LEVEL),
            len(workers),
        )

    @callback
    def handle_event(event: Event) -> None:
        """Enqueue qualifying state changes (no I/O on the event bus)."""
        new_state: State | None = event.data.get("new_state")

        if new_state is None or new_state.state in (
            STATE_UNKNOWN,
            "",
            STATE_UNAVAILABLE,
            None,
        ):
            return

        # Heartbeat is force-enqueued by the interval tick; skip here so the
        # same channel is not POSTed twice in one batch (Sift 400).
        if new_state.entity_id == HEARTBEAT_ENTITY_ID:
            return

        timestamp = (
            dt_util.utcnow().isoformat(timespec="milliseconds").replace("+00:00", "Z")
        )
        for target_runtime in runtime_targets.values():
            _enqueue_state_for_target(target_runtime, new_state, timestamp)

    unsub = hass.bus.async_listen(EVENT_STATE_CHANGED, handle_event)
    hass.data[DOMAIN][DATA_UNSUB] = unsub

    # Diagnostic platforms (YAML discovery).
    hass.async_create_task(
        discovery.async_load_platform(
            hass, Platform.BINARY_SENSOR, DOMAIN, {}, config
        )
    )
    hass.async_create_task(
        discovery.async_load_platform(hass, Platform.SENSOR, DOMAIN, {}, config)
    )

    unsub_heartbeat = None
    if heartbeat is not None:
        interval = int(
            hb_conf.get(CONF_HEARTBEAT_INTERVAL, DEFAULT_HEARTBEAT_INTERVAL)
        )

        @callback
        def _heartbeat_tick(_now) -> None:
            heartbeat.toggle()
            if heartbeat.hass is not None:
                heartbeat.async_write_ha_state()
            # Force ingest (handle_event skips HEARTBEAT_ENTITY_ID to avoid
            # duplicate channel in the same batch when write_ha_state fires).
            timestamp = (
                dt_util.utcnow()
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z")
            )
            point = IngestPoint(
                timestamp=timestamp,
                channel=HEARTBEAT_ENTITY_ID,
                value="on" if heartbeat.is_on else "off",
            )
            for worker in workers:
                worker.enqueue(point)

        unsub_heartbeat = async_track_time_interval(
            hass, _heartbeat_tick, timedelta(seconds=interval)
        )
        hass.data[DOMAIN][DATA_UNSUB_HEARTBEAT] = unsub_heartbeat
        _LOGGER.info(
            "Sift heartbeat enabled every %ss → %s", interval, HEARTBEAT_ENTITY_ID
        )

    async def _on_stop(_event: Event) -> None:
        data = hass.data.get(DOMAIN, {})
        detach_log_handler(data.get(DATA_LOG_HANDLER))
        hb_unsub = data.get(DATA_UNSUB_HEARTBEAT)
        if hb_unsub:
            hb_unsub()
        unsub_fn = data.get(DATA_UNSUB)
        if unsub_fn:
            unsub_fn()
        stop_workers = list(data.get(DATA_WORKERS) or [])
        if stop_workers:
            await asyncio.gather(
                *(worker.stop() for worker in stop_workers),
                return_exceptions=True,
            )
        for session in data.get(DATA_SESSIONS) or []:
            if not session.closed:
                await session.close()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _on_stop)

    # Log inherited/legacy attribute + channel_map summaries without secrets.
    if not multi_target and enabled_targets:
        target = enabled_targets[0]
        if target.attr_allowlist:
            _LOGGER.info(
                "Sift attribute forwarding enabled (%s rule group(s))",
                len(conf.get(CONF_FORWARD_ATTRIBUTES) or []),
            )
        if target.channel_map:
            _LOGGER.info(
                "Sift channel_map enabled (%s mapping(s))", len(target.channel_map)
            )
        _LOGGER.info(
            "Sift ingest ready for asset %s (flush=%.2fs, batch=%s, queue=%s, stale=%ss)",
            target.asset,
            target.flush_interval,
            target.max_batch_points,
            target.queue_maxsize,
            target.health_stale_after,
        )
    elif multi_target:
        _LOGGER.info(
            "Sift multi-target ingest ready (%s enabled / %s configured)",
            len(enabled_targets),
            len(resolved),
        )

    return True
