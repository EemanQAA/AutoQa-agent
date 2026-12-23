import os
import subprocess
import sys
from pathlib import Path


def _load_env_file():
    """Read KEY=value lines from a .env file in the current folder (keys already set in the terminal win)."""
    env = Path.cwd() / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and value and key not in os.environ:
            os.environ[key] = value


_load_env_file()

# Windows defaults to a legacy text encoding; AutoQA reads and writes UTF-8 (e.g. the ★ in the demo shop).
# Restart in UTF-8 mode once, and let every child process (the app, pytest) inherit it.
if not sys.flags.utf8_mode and os.environ.get("PYTHONUTF8") != "1":
    os.environ["PYTHONUTF8"] = "1"
    sys.exit(subprocess.call([sys.executable, "-X", "utf8", "-m", "autoqa", *sys.argv[1:]]))

from .warroom.cli import main  # noqa: E402

main()
