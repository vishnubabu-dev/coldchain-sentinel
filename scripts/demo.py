"""One-command demo: API + simulator + dashboard.

    python scripts/demo.py          # http://127.0.0.1:8000
Then use the dashboard's fault-injection buttons.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DEMO_MODE", "1")

import uvicorn  # noqa: E402

if __name__ == "__main__":
    uvicorn.run(
        "api.main:app",
        host="127.0.0.1",
        port=int(os.environ.get("PORT", "8000")),
    )
