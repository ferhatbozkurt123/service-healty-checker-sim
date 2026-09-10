import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
import main
from database import init_db

@pytest_asyncio.fixture(autouse=True)
async def setup_db():
    await init_db()

@pytest.mark.asyncio
async def test_api_health():
    """Test health check endpoint."""
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as ac:
        response = await ac.get("/api/v1/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert "timestamp" in data

@pytest.mark.asyncio
async def test_api_servers_and_status():
    """Test servers and status list endpoints."""
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as ac:
        res_servers = await ac.get("/api/v1/servers")
        res_status = await ac.get("/api/v1/status")
    assert res_servers.status_code == 200
    assert isinstance(res_servers.json(), list)
    assert res_status.status_code == 200
    assert isinstance(res_status.json(), list)

@pytest.mark.asyncio
async def test_api_export_csv():
    """Test CSV report export endpoint."""
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as ac:
        response = await ac.get("/api/v1/export/csv")
    assert response.status_code == 200
    assert "text/csv" in response.headers["content-type"]
    assert "Sunucu Adı" in response.text
