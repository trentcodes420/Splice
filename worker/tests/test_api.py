from fastapi.testclient import TestClient

from splice.api import create_app


def test_api_requires_the_token(tmp_path):
    app = create_app(tmp_path, "secret", inline_jobs=True)
    client = TestClient(app)
    assert client.get("/health").status_code == 401
    created = client.post("/projects", json={"name": "Desk"}, headers={"Authorization": "Bearer secret"})
    assert created.status_code == 200
    assert created.json()["name"] == "Desk"
