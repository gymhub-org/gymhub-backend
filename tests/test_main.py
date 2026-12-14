import pytest

@pytest.mark.anyio
async def test_root_is_not_exposed(client):
    """The bare host must not reveal anything about the API."""
    response = await client.get("/")
    assert response.status_code == 404


def test_docs_disabled_in_production():
    from app.main import api_docs_config

    assert api_docs_config(is_production=True) == {
        "docs_url": None,
        "redoc_url": None,
        "openapi_url": None,
    }


def test_docs_enabled_outside_production():
    from app.main import api_docs_config

    assert api_docs_config(is_production=False) == {}

@pytest.mark.anyio
async def test_health_check(client):
    """
    Tests the health check endpoint.
    """
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
