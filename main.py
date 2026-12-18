"""Compatibility entry point for hosts that start Python projects with main.py."""
import asyncio
import os
from pathlib import Path

from bot import main


if __name__ == "__main__":
    volume = Path("/data")
    if volume.is_dir() and os.access(volume, os.W_OK):
        os.environ.setdefault("SANTA_DB_PATH", str(volume / "santa.db"))
    asyncio.run(main())
