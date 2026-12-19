import httpx
import pytest

from app.db.session import get_session
from app.main import create_app


@pytest.mark.asyncio
async def test_registration_rejects_blank_email_before_database_access():
    app = create_app()

    async def override_session():
        return None

    app.dependency_overrides[get_session] = override_session

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/users", json={"email": "  "})

    assert response.status_code == 422
