from __future__ import annotations

import os
from pathlib import Path

import uvicorn

from splice.api import create_app


def main() -> None:
    token = os.environ.get("SPLICE_TOKEN")
    if not token:
        raise SystemExit("SPLICE_TOKEN is required")
    host = os.environ.get("SPLICE_HOST", "127.0.0.1")
    if host != "127.0.0.1":
        raise SystemExit("SPLICE_HOST must be 127.0.0.1")
    port = int(os.environ.get("SPLICE_PORT", "47321"))
    data = Path(os.environ.get("SPLICE_DATA_DIR", Path.home() / "Library/Application Support/Splice"))
    app = create_app(data, token, inline_jobs=False)
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
