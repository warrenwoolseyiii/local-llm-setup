import pytest


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    """Isolate tests from ambient OLLAMA_GW_* variables and any ./gateway.yaml."""
    import os

    for key in list(os.environ):
        if key.startswith("OLLAMA_GW_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
