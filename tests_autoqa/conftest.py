import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest


@pytest.fixture(autouse=True)
def _private_health_file(tmp_path, monkeypatch):
    """Tests must not read or write the real 'which AI models worked' memory."""
    from autoqa.core import llm
    monkeypatch.setattr(llm, "HEALTH_FILE", tmp_path / "ai_health.json")