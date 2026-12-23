"""Configuration loading for the ON-CHART AGI bridge (stdlib only)."""
from __future__ import annotations

import copy
import json
import os
from typing import Any, Dict, Optional

_PKG_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(_PKG_DIR, "config.json")
DEFAULT_STATE_DIR = os.path.join(_PKG_DIR, "state")


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_config(path: Optional[str] = None, overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Load config.json (or *path*), apply env overrides and explicit *overrides*."""
    cfg_path = path or os.environ.get("ONCHART_CONFIG") or DEFAULT_CONFIG_PATH
    with open(cfg_path, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    env_map = {
        "ONCHART_HOST": ("host", str),
        "ONCHART_PORT": ("port", int),
        "FCC_BASE_URL": ("fcc_base_url", str),
        "FCC_API_KEY": ("fcc_api_key", str),
    }
    for env_key, (cfg_key, caster) in env_map.items():
        val = os.environ.get(env_key)
        if val:
            cfg[cfg_key] = caster(val)
    if overrides:
        cfg = _deep_merge(cfg, overrides)
    return cfg


def resolve_skills_dir(cfg: Dict[str, Any], config_path: Optional[str] = None) -> str:
    raw = cfg.get("skills_dir") or "../skills"
    if os.path.isabs(raw):
        return raw
    base = os.path.dirname(os.path.abspath(config_path or DEFAULT_CONFIG_PATH))
    return os.path.normpath(os.path.join(base, raw))
