"""Resolve legacy and multi-target Sift YAML into isolated target configs."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

import voluptuous as vol

from .attributes import AttributeAllowlist
from .const import (
    CONF_API_KEY,
    CONF_API_URI,
    CONF_ASSET,
    CONF_BACKOFF_BASE,
    CONF_BACKOFF_MAX,
    CONF_CHANNEL_MAP,
    CONF_ENABLED,
    CONF_FILTER,
    CONF_FLUSH_INTERVAL,
    CONF_FORWARD_ATTRIBUTES,
    CONF_HEALTH_STALE_AFTER,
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
    DEFAULT_MAX_BATCH_POINTS,
    DEFAULT_MAX_RETRIES,
    DEFAULT_QUEUE_MAXSIZE,
    DEFAULT_TARGET_ENABLED,
    DEFAULT_VERIFY_SSL,
)

_LEGACY_CREDENTIAL_KEYS = (CONF_API_URI, CONF_API_KEY, CONF_ASSET)

_INHERIT_KEYS = (
    CONF_FILTER,
    CONF_CHANNEL_MAP,
    CONF_FORWARD_ATTRIBUTES,
    CONF_FLUSH_INTERVAL,
    CONF_MAX_BATCH_POINTS,
    CONF_QUEUE_MAXSIZE,
    CONF_MAX_RETRIES,
    CONF_BACKOFF_BASE,
    CONF_BACKOFF_MAX,
    CONF_HEALTH_STALE_AFTER,
    CONF_VERIFY_SSL,
    CONF_TLS_CA_FILE,
    CONF_RESOLVE_IP,
)

_INHERIT_DEFAULTS: dict[str, Any] = {
    CONF_FILTER: {},
    CONF_CHANNEL_MAP: DEFAULT_CHANNEL_MAP,
    CONF_FORWARD_ATTRIBUTES: DEFAULT_FORWARD_ATTRIBUTES,
    CONF_FLUSH_INTERVAL: DEFAULT_FLUSH_INTERVAL,
    CONF_MAX_BATCH_POINTS: DEFAULT_MAX_BATCH_POINTS,
    CONF_QUEUE_MAXSIZE: DEFAULT_QUEUE_MAXSIZE,
    CONF_MAX_RETRIES: DEFAULT_MAX_RETRIES,
    CONF_BACKOFF_BASE: DEFAULT_BACKOFF_BASE,
    CONF_BACKOFF_MAX: DEFAULT_BACKOFF_MAX,
    CONF_HEALTH_STALE_AFTER: DEFAULT_HEALTH_STALE_AFTER,
    CONF_VERIFY_SSL: DEFAULT_VERIFY_SSL,
    CONF_TLS_CA_FILE: None,
    CONF_RESOLVE_IP: None,
}


@dataclass
class ResolvedTarget:
    """Fully merged settings for one Sift ingest destination."""

    name: str | None
    enabled: bool
    api_uri: str
    api_key: str = field(repr=False)
    asset: str
    entity_filter: Callable[[str], bool]
    channel_map: dict[str, str]
    attr_allowlist: AttributeAllowlist
    flush_interval: float
    max_batch_points: int
    queue_maxsize: int
    max_retries: int
    backoff_base: float
    backoff_max: float
    health_stale_after: int
    verify_ssl: bool
    tls_ca_file: str | None
    resolve_ip: str | None

    @property
    def label(self) -> str:
        """Human-readable target label for logs (never includes secrets)."""
        return self.name or "default"


def as_entity_filter(value: Any) -> Callable[[str], bool]:
    """Normalize a HA FILTER_SCHEMA result (or test stub dict) to a callable."""
    if callable(value):
        return value
    if not value:
        return lambda _entity_id: True

    include_domains = set(value.get("include_domains") or [])
    exclude_domains = set(value.get("exclude_domains") or [])
    include_entities = set(value.get("include_entities") or [])
    exclude_entities = set(value.get("exclude_entities") or [])

    def _filter(entity_id: str) -> bool:
        domain = entity_id.partition(".")[0]
        if include_entities or include_domains:
            if (
                entity_id not in include_entities
                and domain not in include_domains
            ):
                return False
        if entity_id in exclude_entities or domain in exclude_domains:
            return False
        return True

    return _filter


def diagnostic_object_ids(target_name: str | None) -> dict[str, str]:
    """Return diagnostic entity object IDs for legacy or named-target mode.

    Legacy (``target_name is None``) keeps the historical IDs so existing
    dashboards continue to work. Multi-target mode prefixes with the name.
    """
    prefix = "sift" if target_name is None else f"sift_{target_name}"
    return {
        "ingest_ok": f"{prefix}_ingest_ok",
        "last_success": f"{prefix}_last_success",
        "consecutive_failures": f"{prefix}_consecutive_failures",
        "queue_depth": f"{prefix}_queue_depth",
        "dropped_points": f"{prefix}_dropped_points",
    }


def diagnostic_entity_ids(target_name: str | None) -> dict[str, str]:
    """Return full diagnostic entity IDs (domain.object_id)."""
    object_ids = diagnostic_object_ids(target_name)
    return {
        "ingest_ok": f"binary_sensor.{object_ids['ingest_ok']}",
        "last_success": f"sensor.{object_ids['last_success']}",
        "consecutive_failures": f"sensor.{object_ids['consecutive_failures']}",
        "queue_depth": f"sensor.{object_ids['queue_depth']}",
        "dropped_points": f"sensor.{object_ids['dropped_points']}",
    }


def is_multi_target(conf: Mapping[str, Any]) -> bool:
    """Return True when YAML uses the ``targets:`` map."""
    targets = conf.get(CONF_TARGETS)
    return isinstance(targets, Mapping) and bool(targets)


def _pick(
    target_conf: Mapping[str, Any],
    root_conf: Mapping[str, Any],
    key: str,
) -> Any:
    """Return a per-target override, else the top-level value, else the default."""
    if key in target_conf:
        return target_conf[key]
    if key in root_conf:
        return root_conf[key]
    return _INHERIT_DEFAULTS[key]


def validate_tls_options(
    *,
    api_uri: str,
    verify_ssl: bool,
    tls_ca_file: str | None,
    resolve_ip: str | None,
    label: str,
) -> None:
    """Validate TLS / resolver options for one target.

    Raises ``vol.Invalid`` with a message that never includes secrets.
    """
    if tls_ca_file is not None and not str(tls_ca_file).strip():
        raise vol.Invalid(f"{label}: tls_ca_file must be a non-empty path")
    if tls_ca_file and not verify_ssl:
        raise vol.Invalid(
            f"{label}: tls_ca_file requires verify_ssl to be true"
        )
    if resolve_ip:
        try:
            ipaddress.ip_address(str(resolve_ip))
        except ValueError as exc:
            raise vol.Invalid(
                f"{label}: resolve_ip must be a valid IP address"
            ) from exc
        hostname = urlparse(api_uri).hostname
        if not hostname:
            raise vol.Invalid(
                f"{label}: resolve_ip requires api_uri to include a hostname"
            )


def _merged_target_dict(
    *,
    name: str | None,
    target_conf: Mapping[str, Any],
    root_conf: Mapping[str, Any],
    require_credentials: bool,
) -> dict[str, Any]:
    """Merge one target with top-level defaults and validate TLS options."""
    label = f"target {name}" if name else "sift"
    api_uri = target_conf.get(CONF_API_URI, root_conf.get(CONF_API_URI))
    api_key = target_conf.get(CONF_API_KEY, root_conf.get(CONF_API_KEY))
    asset = target_conf.get(CONF_ASSET, root_conf.get(CONF_ASSET))
    enabled = bool(target_conf.get(CONF_ENABLED, DEFAULT_TARGET_ENABLED))

    if require_credentials or enabled:
        missing = [
            key
            for key, value in (
                (CONF_API_URI, api_uri),
                (CONF_API_KEY, api_key),
                (CONF_ASSET, asset),
            )
            if not value
        ]
        if missing:
            raise vol.Invalid(
                f"{label}: missing required key(s): {', '.join(missing)}"
            )

    merged: dict[str, Any] = {
        "name": name,
        CONF_ENABLED: enabled,
        CONF_API_URI: api_uri,
        CONF_API_KEY: api_key,
        CONF_ASSET: asset,
    }
    for key in _INHERIT_KEYS:
        merged[key] = _pick(target_conf, root_conf, key)

    if api_uri:
        validate_tls_options(
            api_uri=str(api_uri),
            verify_ssl=bool(merged[CONF_VERIFY_SSL]),
            tls_ca_file=merged[CONF_TLS_CA_FILE],
            resolve_ip=merged[CONF_RESOLVE_IP],
            label=label,
        )
    return merged


def resolve_target_dicts(conf: Mapping[str, Any]) -> tuple[bool, list[dict[str, Any]]]:
    """Validate mode rules and return merged target dicts (including disabled).

    Mixing top-level ``api_uri`` / ``api_key`` / ``asset`` with ``targets:`` is
    rejected so the active mode is unambiguous.
    """
    multi = CONF_TARGETS in conf and conf.get(CONF_TARGETS) is not None
    has_legacy = any(key in conf for key in _LEGACY_CREDENTIAL_KEYS)

    if multi and has_legacy:
        raise vol.Invalid(
            "Cannot mix top-level api_uri/api_key/asset with targets; "
            "use either legacy single-target keys or a targets map"
        )

    if multi:
        raw_targets = conf.get(CONF_TARGETS) or {}
        if not isinstance(raw_targets, Mapping) or not raw_targets:
            raise vol.Invalid("targets must be a non-empty map of named targets")
        merged = [
            _merged_target_dict(
                name=str(name),
                target_conf=target_conf or {},
                root_conf=conf,
                require_credentials=True,
            )
            for name, target_conf in raw_targets.items()
        ]
        return True, merged

    missing = [key for key in _LEGACY_CREDENTIAL_KEYS if not conf.get(key)]
    if missing:
        raise vol.Invalid(
            f"required key not provided: {', '.join(missing)}"
        )

    validate_tls_options(
        api_uri=str(conf[CONF_API_URI]),
        verify_ssl=bool(conf.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL)),
        tls_ca_file=conf.get(CONF_TLS_CA_FILE),
        resolve_ip=conf.get(CONF_RESOLVE_IP),
        label="sift",
    )
    legacy = _merged_target_dict(
        name=None,
        target_conf=conf,
        root_conf=conf,
        require_credentials=True,
    )
    return False, [legacy]


def resolve_targets(conf: Mapping[str, Any]) -> tuple[bool, list[ResolvedTarget]]:
    """Build runtime target objects from validated YAML config."""
    multi, merged_targets = resolve_target_dicts(conf)
    resolved: list[ResolvedTarget] = []
    for item in merged_targets:
        resolved.append(
            ResolvedTarget(
                name=item["name"],
                enabled=bool(item[CONF_ENABLED]),
                api_uri=str(item[CONF_API_URI]),
                api_key=str(item[CONF_API_KEY]),
                asset=str(item[CONF_ASSET]),
                entity_filter=as_entity_filter(item.get(CONF_FILTER)),
                channel_map=dict(item.get(CONF_CHANNEL_MAP) or {}),
                attr_allowlist=AttributeAllowlist.from_config(
                    item.get(CONF_FORWARD_ATTRIBUTES)
                ),
                flush_interval=float(item[CONF_FLUSH_INTERVAL]),
                max_batch_points=int(item[CONF_MAX_BATCH_POINTS]),
                queue_maxsize=int(item[CONF_QUEUE_MAXSIZE]),
                max_retries=int(item[CONF_MAX_RETRIES]),
                backoff_base=float(item[CONF_BACKOFF_BASE]),
                backoff_max=float(item[CONF_BACKOFF_MAX]),
                health_stale_after=int(item[CONF_HEALTH_STALE_AFTER]),
                verify_ssl=bool(item[CONF_VERIFY_SSL]),
                tls_ca_file=item.get(CONF_TLS_CA_FILE),
                resolve_ip=item.get(CONF_RESOLVE_IP),
            )
        )
    return multi, resolved
