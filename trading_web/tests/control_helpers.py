"""Test helper (Phase 6a, Deliverable 7): send a legacy mutating route's request through the control plane.

Since Deliverable 7 every non-GET route outside ``/api/control/*`` answers 403 to a viewer, so tests
that still exercise the moved actions post to the control action with the confirm phrase it needs.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from trading_web.control_plane import ACTIONS, LEGACY_POST_ROUTES

CONTROL_HEADERS = {"X-Control-Who": "test"}


def as_control(path: str, body: Optional[Dict[str, Any]]) -> Tuple[str, Optional[Dict[str, Any]]]:
    """Map a legacy POST path to ``/api/control/<action>`` and add the action's confirm phrase."""
    action = LEGACY_POST_ROUTES.get(path)
    if action is None:
        return path, body
    return f"/api/control/{action}", {**(body or {}), "confirm": ACTIONS[action][0]}
