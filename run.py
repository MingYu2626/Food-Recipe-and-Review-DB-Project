"""
Entry point for the Food Recipe Search Flask app.

    $ python3 run.py            # http://127.0.0.1:8000
    $ FLASK_DEBUG=1 python3 run.py   # auto-reload on file changes

Reads DB credentials from db/config.ini (same file the loaders use).
"""
from __future__ import annotations

import os

from app import create_app


if __name__ == "__main__":
    app = create_app()
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("FLASK_PORT", 8000)),
        debug=bool(os.environ.get("FLASK_DEBUG", "")),
    )
