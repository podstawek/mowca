import pytest

from mowca import irish


@pytest.fixture(autouse=True)
def _no_phrase_carried_over(monkeypatch):
    """The phrase last said in Irish or Japanese is module state: none between tests."""
    monkeypatch.setattr(irish, "PHRASE", {"asked": "", "said": "", "lang": "", "at": -1e9})
