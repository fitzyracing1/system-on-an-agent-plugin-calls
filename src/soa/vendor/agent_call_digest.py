"""Canonical JSON and sha256 state sealing, vendored from agent-call-system.

Source: https://github.com/fitzyracing1/agent-call-system at c7ce1b8,
``agent_call_system/call.py`` (``canonical``, ``digest``, ``seal``). Copied
unchanged apart from this docstring so the carried state of this plugin uses
exactly the same tamper digest as agent-call-system. MIT, same author.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(obj: Any) -> str:
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


def seal(body: dict[str, Any]) -> dict[str, Any]:
    """Return the state as carried: body plus its sha256 digest."""
    state = copy.deepcopy(body)
    state["digest"] = digest(body)
    return state
