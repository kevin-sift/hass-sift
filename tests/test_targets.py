"""Config, inheritance, and entity-id tests for multi-target Sift."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import voluptuous as vol

ROOT = Path(__file__).resolve().parents[1]


def _load_pkg():
    pkg = type(sys)("custom_components.sift")
    pkg.__path__ = [str(ROOT / "custom_components" / "sift")]
    sys.modules.setdefault("custom_components", type(sys)("custom_components"))
    sys.modules["custom_components"].__path__ = [str(ROOT / "custom_components")]
    sys.modules["custom_components.sift"] = pkg

    for name in (
        "const",
        "channels",
        "schemas",
        "ingest",
        "attributes",
        "targets",
    ):
        path = ROOT / "custom_components" / "sift" / f"{name}.py"
        mod_name = f"custom_components.sift.{name}"
        spec = importlib.util.spec_from_file_location(mod_name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        assert spec.loader
        spec.loader.exec_module(mod)
        setattr(pkg, name, mod)
    return pkg


pkg = _load_pkg()
CONFIG_SCHEMA = pkg.schemas.CONFIG_SCHEMA
DOMAIN = pkg.const.DOMAIN
resolve_targets = pkg.targets.resolve_targets
diagnostic_entity_ids = pkg.targets.diagnostic_entity_ids
diagnostic_object_ids = pkg.targets.diagnostic_object_ids


def _legacy(**overrides):
    conf = {
        "api_uri": "https://example.test/api/v2/ingest",
        "api_key": "legacy-key",
        "asset": "limburghome_ha",
    }
    conf.update(overrides)
    return {DOMAIN: conf}


def _multi(**targets):
    return {
        DOMAIN: {
            "flush_interval": 0.5,
            "channel_map": {"sensor.a": "home.a"},
            "targets": targets,
        }
    }


def test_legacy_schema_still_requires_credentials() -> None:
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: {"asset": "x"}})


def test_legacy_schema_accepts_single_target() -> None:
    conf = CONFIG_SCHEMA(_legacy())
    sift = conf[DOMAIN]
    assert sift["api_uri"] == "https://example.test/api/v2/ingest"
    assert sift["asset"] == "limburghome_ha"
    assert "targets" not in sift
    multi, targets = resolve_targets(sift)
    assert multi is False
    assert len(targets) == 1
    assert targets[0].name is None
    assert targets[0].enabled is True
    assert targets[0].verify_ssl is True


def test_multi_target_schema_accepts_named_map() -> None:
    conf = CONFIG_SCHEMA(
        _multi(
            local={
                "api_uri": "https://api.sift.test:8443/api/v2/ingest",
                "api_key": "local-key",
                "asset": "home",
                "resolve_ip": "192.168.50.185",
                "tls_ca_file": "/config/sift-local-ca.pem",
            },
            dev={
                "enabled": False,
                "api_uri": "https://api.development.siftstack.com/api/v2/ingest",
                "api_key": "dev-key",
                "asset": "home",
            },
        )
    )
    sift = conf[DOMAIN]
    multi, targets = resolve_targets(sift)
    assert multi is True
    by_name = {t.name: t for t in targets}
    assert by_name["local"].enabled is True
    assert by_name["dev"].enabled is False
    assert by_name["local"].flush_interval == 0.5
    assert by_name["local"].channel_map == {"sensor.a": "home.a"}
    assert by_name["local"].resolve_ip == "192.168.50.185"
    assert by_name["dev"].channel_map == {"sensor.a": "home.a"}


def test_rejects_mixing_legacy_credentials_and_targets() -> None:
    with pytest.raises(vol.Invalid, match="Cannot mix"):
        CONFIG_SCHEMA(
            {
                DOMAIN: {
                    "api_uri": "https://example.test/api/v2/ingest",
                    "api_key": "k",
                    "asset": "a",
                    "targets": {
                        "dev": {
                            "api_uri": "https://dev.test/api/v2/ingest",
                            "api_key": "k2",
                            "asset": "a",
                        }
                    },
                }
            }
        )


def test_rejects_invalid_target_name() -> None:
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA(
            _multi(
                **{
                    "Dev-Env": {
                        "api_uri": "https://example.test/api/v2/ingest",
                        "api_key": "k",
                        "asset": "a",
                    }
                }
            )
        )


def test_rejects_empty_targets_map() -> None:
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA({DOMAIN: {"targets": {}}})


def test_per_target_channel_map_override() -> None:
    conf = CONFIG_SCHEMA(
        _multi(
            local={
                "api_uri": "https://example.test/api/v2/ingest",
                "api_key": "k",
                "asset": "a",
                "channel_map": {"sensor.a": "local.a"},
            },
            dev={
                "api_uri": "https://dev.test/api/v2/ingest",
                "api_key": "k2",
                "asset": "a",
            },
        )
    )
    _multi_flag, targets = resolve_targets(conf[DOMAIN])
    by_name = {t.name: t for t in targets}
    assert by_name["local"].channel_map == {"sensor.a": "local.a"}
    assert by_name["dev"].channel_map == {"sensor.a": "home.a"}


def test_per_target_filter_override() -> None:
    conf = CONFIG_SCHEMA(
        {
            DOMAIN: {
                "filter": {"include_domains": ["sensor"]},
                "targets": {
                    "local": {
                        "api_uri": "https://example.test/api/v2/ingest",
                        "api_key": "k",
                        "asset": "a",
                        "filter": {"include_domains": ["climate"]},
                    },
                    "dev": {
                        "api_uri": "https://dev.test/api/v2/ingest",
                        "api_key": "k2",
                        "asset": "a",
                    },
                },
            }
        }
    )
    _multi_flag, targets = resolve_targets(conf[DOMAIN])
    by_name = {t.name: t for t in targets}
    assert by_name["local"].entity_filter("climate.thermostat") is True
    assert by_name["local"].entity_filter("sensor.temp") is False
    assert by_name["dev"].entity_filter("sensor.temp") is True
    assert by_name["dev"].entity_filter("climate.thermostat") is False


def test_tls_validation_rejects_ca_with_verify_false() -> None:
    with pytest.raises(vol.Invalid, match="tls_ca_file requires verify_ssl"):
        CONFIG_SCHEMA(
            _legacy(verify_ssl=False, tls_ca_file="/config/ca.pem")
        )


def test_tls_validation_rejects_bad_resolve_ip() -> None:
    with pytest.raises(vol.Invalid):
        CONFIG_SCHEMA(_legacy(resolve_ip="not-an-ip"))


def test_tls_validation_accepts_ipv4_and_ipv6() -> None:
    CONFIG_SCHEMA(_legacy(resolve_ip="192.168.50.185"))
    CONFIG_SCHEMA(_legacy(resolve_ip="::1"))


def test_legacy_entity_ids_unchanged() -> None:
    ids = diagnostic_entity_ids(None)
    assert ids == {
        "ingest_ok": "binary_sensor.sift_ingest_ok",
        "last_success": "sensor.sift_last_success",
        "consecutive_failures": "sensor.sift_consecutive_failures",
        "queue_depth": "sensor.sift_queue_depth",
        "dropped_points": "sensor.sift_dropped_points",
    }
    objects = diagnostic_object_ids(None)
    assert objects["ingest_ok"] == "sift_ingest_ok"
    assert objects["last_success"] == "sift_last_success"


def test_multi_target_entity_ids() -> None:
    ids = diagnostic_entity_ids("local")
    assert ids == {
        "ingest_ok": "binary_sensor.sift_local_ingest_ok",
        "last_success": "sensor.sift_local_last_success",
        "consecutive_failures": "sensor.sift_local_consecutive_failures",
        "queue_depth": "sensor.sift_local_queue_depth",
        "dropped_points": "sensor.sift_local_dropped_points",
    }


def test_resolved_target_repr_hides_api_key() -> None:
    conf = CONFIG_SCHEMA(_legacy(api_key="super-secret-key"))
    _multi_flag, targets = resolve_targets(conf[DOMAIN])
    rendered = repr(targets[0])
    assert "super-secret-key" not in rendered
    assert "api_key" not in rendered
