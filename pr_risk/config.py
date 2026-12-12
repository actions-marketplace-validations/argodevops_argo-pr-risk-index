"""Load a repo's PR Risk Index config over the defaults and validate it."""

from __future__ import annotations

import copy
from pathlib import Path

import yaml

DEFAULT_CONFIG_FILE = Path(__file__).with_name("default-config.yml")
SIGNAL_NAMES = ("size", "surface_area", "critical_files", "deploy_blast_radius", "validation")
MERGED_SECTIONS = ("ai_review", "approvals", "auto_merge", "overrides")


class ConfigError(ValueError):
    pass


def default_config() -> dict:
    return yaml.safe_load(DEFAULT_CONFIG_FILE.read_text())


def load_config(text: str | None) -> dict:
    """Merge the repo's YAML text (or nothing) over the defaults."""
    cfg = default_config()
    if text:
        try:
            user = yaml.safe_load(text) or {}
        except yaml.YAMLError as exc:
            raise ConfigError(f"config is not valid YAML: {exc}") from exc
        if not isinstance(user, dict):
            raise ConfigError("config must be a YAML mapping")
        cfg = merge(cfg, user)
    validate(cfg)
    return cfg


def merge(base: dict, user: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in user.items():
        if key == "signals":
            if not isinstance(value, dict):
                raise ConfigError("signals must be a mapping")
            for name, settings in value.items():
                if name not in SIGNAL_NAMES:
                    raise ConfigError(f"unknown signal '{name}' (expected one of {', '.join(SIGNAL_NAMES)})")
                if not isinstance(settings, dict):
                    raise ConfigError(f"signals.{name} must be a mapping")
                out["signals"][name].update(copy.deepcopy(settings))
        elif key in MERGED_SECTIONS:
            if not isinstance(value, dict):
                raise ConfigError(f"{key} must be a mapping")
            out[key].update(copy.deepcopy(value))
        else:
            out[key] = copy.deepcopy(value)
    return out


def validate(cfg: dict) -> None:
    if cfg.get("version") != 1:
        raise ConfigError("version must be 1")
    if cfg.get("mode") not in ("advisory", "enforce"):
        raise ConfigError("mode must be 'advisory' or 'enforce'")

    total = 0.0
    for name in SIGNAL_NAMES:
        weight = cfg["signals"][name].get("weight")
        if not isinstance(weight, (int, float)) or weight < 0:
            raise ConfigError(f"signals.{name}.weight must be a number >= 0")
        total += weight
    if total <= 0:
        raise ConfigError("at least one signal needs a weight above 0")

    size = cfg["signals"]["size"]
    if size.get("scale") not in ("log", "linear"):
        raise ConfigError("signals.size.scale must be 'log' or 'linear'")
    if not 0 < size["low_lines"] < size["high_lines"]:
        raise ConfigError("signals.size needs 0 < low_lines < high_lines")
    dw = size.get("deletion_weight", 1)
    if not isinstance(dw, (int, float)) or not 0 <= dw <= 1:
        raise ConfigError("signals.size.deletion_weight must be between 0 and 1")
    hours = size.get("recent_window_hours", 0)
    if not isinstance(hours, (int, float)) or hours < 0:
        raise ConfigError("signals.size.recent_window_hours must be a number >= 0")
    if not isinstance(cfg["signals"]["validation"].get("match_tests", True), bool):
        raise ConfigError("signals.validation.match_tests must be true or false")
    if cfg["signals"]["surface_area"]["high_files"] < 2:
        raise ConfigError("signals.surface_area.high_files must be at least 2")
    for name in ("critical_files", "deploy_blast_radius"):
        paths = cfg["signals"][name].get("paths") or {}
        if not isinstance(paths, dict):
            raise ConfigError(f"signals.{name}.paths must map a glob to a % (0-100)")
        for pattern, pct in list(paths.items()) + [("default", cfg["signals"][name].get("default", 0))]:
            if not isinstance(pct, (int, float)) or not 0 <= pct <= 100:
                raise ConfigError(f"signals.{name}: '{pattern}' must be a % between 0 and 100")

    tiers = cfg.get("tiers")
    if not isinstance(tiers, list) or not tiers:
        raise ConfigError("tiers must be a non-empty list")
    last = -1
    for tier in tiers:
        for key in ("name", "max", "approvals"):
            if key not in tier:
                raise ConfigError(f"each tier needs '{key}'")
        if tier["max"] <= last:
            raise ConfigError("tiers must be in ascending order of max")
        if not isinstance(tier["approvals"], int) or tier["approvals"] < 0:
            raise ConfigError("tier approvals must be a whole number >= 0")
        last = tier["max"]
        tier.setdefault("require_ai_review", False)
        tier.setdefault("auto_merge", False)
        tier.setdefault("label", f"risk:{tier['name']}")
    if last < 100:
        raise ConfigError("the last tier's max must be 100")
    names = [t["name"] for t in tiers]
    if len(set(names)) != len(names):
        raise ConfigError("tier names must be unique")
    floors = cfg["signals"]["critical_files"].get("min_tier") or {}
    if not isinstance(floors, dict):
        raise ConfigError("signals.critical_files.min_tier must map a glob to a tier name")
    for pattern, name in floors.items():
        if name not in names:
            raise ConfigError(f"signals.critical_files.min_tier: '{pattern}' names unknown tier '{name}' "
                              f"(tiers: {', '.join(names)})")

    if cfg["approvals"].get("required_permission", "write") not in ("write", "admin"):
        raise ConfigError("approvals.required_permission must be write or admin")

    wait = cfg["ai_review"].get("wait_minutes", 0)
    if not isinstance(wait, (int, float)) or isinstance(wait, bool) or not 0 <= wait <= 30:
        raise ConfigError("ai_review.wait_minutes must be a number of minutes from 0 to 30")
    if not isinstance(cfg["ai_review"].get("require_approval", False), bool):
        raise ConfigError("ai_review.require_approval must be true or false")
    if cfg["auto_merge"].get("method") not in ("merge", "squash", "rebase"):
        raise ConfigError("auto_merge.method must be merge, squash or rebase")
    cap = cfg["approvals"].get("max_required")
    if cap is not None and (not isinstance(cap, int) or cap < 0):
        raise ConfigError("approvals.max_required must be a whole number or null")
