import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture(autouse=True)
def _private_state(tmp_path, monkeypatch):
    """Tests never touch the real safety-stop file or approved-rules file."""
    import swing
    import swing_rules as R
    monkeypatch.setattr(swing, "GUARD_FILE", tmp_path / "paper_guard.json")
    monkeypatch.setattr(R, "RULES_FILE", str(tmp_path / "rules_override.json"))
    monkeypatch.setattr(swing, "ALL_FILE", tmp_path / "swing_all.json")
    monkeypatch.setattr(R, "SETTINGS_FILE", str(tmp_path / "paper_settings.json"))
    monkeypatch.setattr(swing, "ALT_FILE", tmp_path / "paper_options_other_expiry.csv")
