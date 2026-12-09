import pytest

from paper_rag import web_server


@pytest.fixture(autouse=True)
def _allow_testclient_host(monkeypatch):
    # Starlette's TestClient sends `Host: testserver`; production only allows loopback.
    monkeypatch.setattr(
        web_server, "ALLOWED_HOSTNAMES", web_server.ALLOWED_HOSTNAMES | {"testserver"}
    )
