"""Confirm interactive Project Explorer selection after a single locate request."""
from __future__ import annotations

import logging
import time
from typing import Callable


def locate_and_confirm(call: Callable, object_id: str, is_cancelled: Callable[[], bool]) -> bool:
    """2017 can return no payload on success. Read the selection without retrying the command."""
    target = object_id.strip("{}").casefold()
    if not target or is_cancelled():
        return False
    try:
        call(
            "ak.wwise.ui.commands.execute",
            {"command": "FindInProjectExplorerSyncGroup1", "objects": [object_id]},
            {},
        )
        deadline = time.monotonic() + 2.0
        while not is_cancelled() and time.monotonic() < deadline:
            response = call("ak.wwise.ui.getSelectedObjects", {}, {"return": ["id"]})
            rows = response.get("objects") if isinstance(response, dict) else None
            if not isinstance(rows, list):
                return False
            if any(
                isinstance(row, dict) and str(row.get("id") or "").strip("{}").casefold() == target
                for row in rows
            ):
                return True
            time.sleep(0.1)
    except Exception:
        # The Wwise client may disconnect during this optional UI operation.
        logging.getLogger(__name__).debug("Wwise selection could not be verified", exc_info=True)
    return False
