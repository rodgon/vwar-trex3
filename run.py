"""Entrypoint to launch the DM58 / VWAR T-Rex 3 web control center."""

from __future__ import annotations

import uvicorn


def main() -> None:
    """Run the FastAPI server via Uvicorn on localhost."""
    uvicorn.run("app.server:app", host="127.0.0.1", port=8765, reload=False)


if __name__ == "__main__":
    main()
