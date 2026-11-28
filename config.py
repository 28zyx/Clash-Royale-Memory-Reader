"""Centralized configuration loader for Clash Royale Memory Reader.

Reads settings from environment variables and an optional local `.env` file
in the project root (no external dependencies required).
"""
import os
import shutil
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _load_dotenv(env_path: Path) -> None:
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv(BASE_DIR / ".env")

HOST: str = os.getenv("CR_HOST", "127.0.0.1")
PORT: int = int(os.getenv("CR_PORT", "8799"))
ADB_PATH: str = os.getenv("CR_ADB_PATH") or shutil.which("adb") or "adb"
ADB_SERIAL: str = os.getenv("CR_ADB_SERIAL", "emulator-5554")
CSV_DIR: Path = Path(os.getenv("CR_CSV_DIR") or (BASE_DIR / "csv_logic"))
GUEST_MR_PATH: str = os.getenv("CR_GUEST_MR_PATH", "/data/local/tmp/mr")
