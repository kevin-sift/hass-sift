"""Config and payload schemas for the Sift component."""

from __future__ import annotations

import ipaddress

import voluptuous as vol
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entityfilter import FILTER_SCHEMA

from .const import (
    CONF_API_KEY,
    CONF_API_URI,
    CONF_ASSET,
    CONF_ATTR_ATTRIBUTES,
    CONF_ATTR_DOMAIN,
    CONF_ATTR_ENTITY_ID,
    CONF_BACKOFF_BASE,
    CONF_BACKOFF_MAX,
    CONF_CHANNEL_MAP,
    CONF_ENABLED,
    CONF_FILTER,
    CONF_FLUSH_INTERVAL,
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
    CONF_MAX_BATCH_POINTS,
    CONF_MAX_RETRIES,
    CONF_QUEUE_MAXSIZE,
    CONF_RESOLVE_IP,
    CONF_TARGETS,
    CONF_TLS_CA_FILE,
    CONF_VERIFY_SSL,
    DEFAULT_BACKOFF_BASE,
    DEFAULT_BACKOFF_MAX,
    DEFAULT_CHANNEL_MAP,
    DEFAULT_FLUSH_INTERVAL,
    DEFAULT_FORWARD_ATTRIBUTES,
    DEFAULT_HEALTH_STALE_AFTER,
    DEFAULT_HEARTBEAT_ENABLED,
    DEFAULT_HEARTBEAT_INTERVAL,
    DEFAULT_LOGS_CHANNEL,
    DEFAULT_LOGS_ENABLED,
    DEFAULT_LOGS_LEVEL,
    DEFAULT_LOGS_MAX_LENGTH,
    DEFAULT_MAX_BATCH_POINTS,
    DEFAULT_MAX_RETRIES,
    DEFAULT_QUEUE_MAXSIZE,
    DEFAULT_TARGET_ENABLED,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
    TARGET_NAME_PATTERN,
)

_ATTR_LIST = vol.All(cv.ensure_list, [cv.string], vol.Length(min=1))

# entity_id → dotted channel; reject empty keys/values
CHANNEL_MAP_SCHEMA = vol.Schema(
    {
        vol.All(cv.string, vol.Length(min=1)): vol.All(cv.string, vol.Length(min=1))
    }
)

FORWARD_ATTRIBUTES_ENTRY_SCHEMA = vol.Any(
    vol.Schema(
        {
            vol.Required(CONF_ATTR_ENTITY_ID): cv.string,
            vol.Required(CONF_ATTR_ATTRIBUTES): _ATTR_LIST,
        }
    ),
    vol.Schema(
        {
            vol.Required(CONF_ATTR_DOMAIN): cv.string,
            vol.Required(CONF_ATTR_ATTRIBUTES): _ATTR_LIST,
        }
    ),
)

TARGET_NAME_SCHEMA = vol.All(cv.string, vol.Match(TARGET_NAME_PATTERN))

_FLUSH_INTERVAL = vol.All(vol.Coerce(float), vol.Range(min=0.05, max=60))
_MAX_BATCH_POINTS = vol.All(vol.Coerce(int), vol.Range(min=1, max=1000))
_QUEUE_MAXSIZE = vol.All(vol.Coerce(int), vol.Range(min=10, max=100000))
_MAX_RETRIES = vol.All(vol.Coerce(int), vol.Range(min=0, max=20))
_BACKOFF_BASE = vol.All(vol.Coerce(float), vol.Range(min=0.05, max=60))
_BACKOFF_MAX = vol.All(vol.Coerce(float), vol.Range(min=0.5, max=600))
_HEALTH_STALE_AFTER = vol.All(vol.Coerce(int), vol.Range(min=30, max=86400))
_FORWARD_ATTRIBUTES = vol.All(
    cv.ensure_list, [FORWARD_ATTRIBUTES_ENTRY_SCHEMA]
)


def _ip_address(value: str) -> str:
    """Validate that a value is an IPv4 or IPv6 address."""
    try:
        ipaddress.ip_address(value)
    except ValueError as exc:
        raise vol.Invalid("resolve_ip must be a valid IP address") from exc
    return value


_TLS_CA_FILE = vol.All(cv.string, vol.Length(min=1))
_RESOLVE_IP = vol.All(cv.string, _ip_address)

# Per-target overrides inherit top-level defaults when omitted.
TARGET_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_ENABLED, default=DEFAULT_TARGET_ENABLED): cv.boolean,
        vol.Required(CONF_API_URI): cv.string,
        vol.Required(CONF_API_KEY): cv.string,
        vol.Required(CONF_ASSET): cv.string,
        vol.Optional(CONF_FILTER): FILTER_SCHEMA,
        vol.Optional(CONF_CHANNEL_MAP): CHANNEL_MAP_SCHEMA,
        vol.Optional(CONF_FORWARD_ATTRIBUTES): _FORWARD_ATTRIBUTES,
        vol.Optional(CONF_FLUSH_INTERVAL): _FLUSH_INTERVAL,
        vol.Optional(CONF_MAX_BATCH_POINTS): _MAX_BATCH_POINTS,
        vol.Optional(CONF_QUEUE_MAXSIZE): _QUEUE_MAXSIZE,
        vol.Optional(CONF_MAX_RETRIES): _MAX_RETRIES,
        vol.Optional(CONF_BACKOFF_BASE): _BACKOFF_BASE,
        vol.Optional(CONF_BACKOFF_MAX): _BACKOFF_MAX,
        vol.Optional(CONF_HEALTH_STALE_AFTER): _HEALTH_STALE_AFTER,
        vol.Optional(CONF_VERIFY_SSL): cv.boolean,
        vol.Optional(CONF_TLS_CA_FILE): _TLS_CA_FILE,
        vol.Optional(CONF_RESOLVE_IP): _RESOLVE_IP,
    }
)


def _validate_sift_config(conf: dict) -> dict:
    """Enforce legacy vs multi-target mode and TLS option consistency."""
    from .targets import resolve_target_dicts

    resolve_target_dicts(conf)
    return conf


CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.All(
            vol.Schema(
                {
                    vol.Optional(CONF_API_URI): cv.string,
                    vol.Optional(CONF_API_KEY): cv.string,
                    vol.Optional(CONF_ASSET): cv.string,
                    vol.Optional(CONF_FILTER, default={}): FILTER_SCHEMA,
                    vol.Optional(
                        CONF_CHANNEL_MAP, default=DEFAULT_CHANNEL_MAP
                    ): CHANNEL_MAP_SCHEMA,
                    vol.Optional(
                        CONF_FLUSH_INTERVAL, default=DEFAULT_FLUSH_INTERVAL
                    ): _FLUSH_INTERVAL,
                    vol.Optional(
                        CONF_MAX_BATCH_POINTS, default=DEFAULT_MAX_BATCH_POINTS
                    ): _MAX_BATCH_POINTS,
                    vol.Optional(
                        CONF_QUEUE_MAXSIZE, default=DEFAULT_QUEUE_MAXSIZE
                    ): _QUEUE_MAXSIZE,
                    vol.Optional(
                        CONF_MAX_RETRIES, default=DEFAULT_MAX_RETRIES
                    ): _MAX_RETRIES,
                    vol.Optional(
                        CONF_BACKOFF_BASE, default=DEFAULT_BACKOFF_BASE
                    ): _BACKOFF_BASE,
                    vol.Optional(
                        CONF_BACKOFF_MAX, default=DEFAULT_BACKOFF_MAX
                    ): _BACKOFF_MAX,
                    vol.Optional(
                        CONF_HEALTH_STALE_AFTER, default=DEFAULT_HEALTH_STALE_AFTER
                    ): _HEALTH_STALE_AFTER,
                    vol.Optional(CONF_HEARTBEAT): vol.Schema(
                        {
                            vol.Optional(
                                CONF_HEARTBEAT_ENABLED,
                                default=DEFAULT_HEARTBEAT_ENABLED,
                            ): cv.boolean,
                            vol.Optional(
                                CONF_HEARTBEAT_INTERVAL,
                                default=DEFAULT_HEARTBEAT_INTERVAL,
                            ): vol.All(vol.Coerce(int), vol.Range(min=10, max=3600)),
                        }
                    ),
                    vol.Optional(CONF_FORWARD_LOGS): vol.Schema(
                        {
                            vol.Optional(
                                CONF_LOGS_ENABLED, default=DEFAULT_LOGS_ENABLED
                            ): cv.boolean,
                            vol.Optional(
                                CONF_LOGS_LEVEL, default=DEFAULT_LOGS_LEVEL
                            ): vol.In(
                                ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
                            ),
                            vol.Optional(CONF_LOGS_LOGGERS, default=[]): vol.All(
                                cv.ensure_list, [cv.string]
                            ),
                            vol.Optional(
                                CONF_LOGS_CHANNEL, default=DEFAULT_LOGS_CHANNEL
                            ): cv.string,
                            vol.Optional(
                                CONF_LOGS_MAX_LENGTH, default=DEFAULT_LOGS_MAX_LENGTH
                            ): vol.All(vol.Coerce(int), vol.Range(min=50, max=4000)),
                        }
                    ),
                    vol.Optional(
                        CONF_FORWARD_ATTRIBUTES, default=DEFAULT_FORWARD_ATTRIBUTES
                    ): _FORWARD_ATTRIBUTES,
                    vol.Optional(
                        CONF_VERIFY_SSL, default=DEFAULT_VERIFY_SSL
                    ): cv.boolean,
                    vol.Optional(CONF_TLS_CA_FILE): _TLS_CA_FILE,
                    vol.Optional(CONF_RESOLVE_IP): _RESOLVE_IP,
                    vol.Optional(CONF_TARGETS): vol.Schema(
                        {TARGET_NAME_SCHEMA: TARGET_SCHEMA}
                    ),
                }
            ),
            _validate_sift_config,
        )
    },
    extra=vol.ALLOW_EXTRA,
)

STATE_VALUE_SCHEMA = vol.Any(
    vol.All(vol.Coerce(float), lambda v: round(v, 2)),
    vol.Coerce(str),
    vol.Coerce(bool),
)

PAYLOAD_SCHEMA = vol.Schema(
    {
        vol.Required("asset_name"): str,
        vol.Required("data"): [
            {
                vol.Required("timestamp"): str,
                vol.Required("values"): [
                    {
                        vol.Required("channel"): str,
                        vol.Required("value"): STATE_VALUE_SCHEMA,
                    }
                ],
            }
        ],
    }
)
