"""Local/EC2 entry-point. Use `python run.py` or `uvicorn app.main:app`."""
from __future__ import annotations

import uvicorn

from app.config import SETTINGS


def main() -> None:
    uvicorn.run(
        "app.main:app",
        host=SETTINGS.backend_host,
        port=SETTINGS.backend_port,
        reload=SETTINGS.backend_reload,
    )


if __name__ == "__main__":
    main()
