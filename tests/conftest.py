import pytest
import requests


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Unit tests must not depend on live job boards."""
    def blocked(self, method, url, *args, **kwargs):
        raise requests.ConnectionError(f"network blocked in tests: {method} {url}")
    monkeypatch.setattr(requests.Session, "request", blocked)
