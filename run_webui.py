"""Launch the WebView2 prototype from the watt package directory."""
from __future__ import annotations

import sys
from pathlib import Path

_parent = Path(__file__).resolve().parent
if str(_parent) not in sys.path:
    sys.path.insert(0, str(_parent))

from watt.webui.app import main

if __name__ == "__main__":
    raise SystemExit(main())
