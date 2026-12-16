import json
import uuid

import pytest
from fastapi.testclient import TestClient
from app.api import auth
from app.db import execute, fetch_all, fetch_one, transaction
from app.main import app
from app.migrations import run_migrations
from app.services import study_meetings

BASE = "/api/v1/reflections"


@pytest.fixture
def library():
    token = uuid.uuid4().hex[:12]
    with transaction() as c:
        for key, kind, parent in (("region", "REGIONAL_CENTER", "org-suzhou"),
                                  ("first", "CLASS", "region" + token),
                                  ("second", "CLASS", "region" + token)):
            uid = key + token
            execute(c, "INSERT INTO org_units(id,unit_code,name,unit_type,parent_id,is_active,"
                    "created_at,updated_at) VALUES (?,?,?,?,?,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                    (uid, uid, key, kind, parent))
    client = TestClient(app)
    data = dict(class_id="first" + token, shared_on="2024-02-29", author="示例分享人",
                title="持续改善", body="每周复盘" + token)
    assert client.post(BASE, json=data).status_code == 401
    login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "test-admin-password"})
    client.headers["Authorization"] = "Bearer " + login.json()["data"]["access_token"]
    return client, data, token


def test_archive_roundtrip_and_scope(library, monkeypatch):
    client, data, token = library
    other = {**data, "class_id": "second" + token}
    aid, bid = [client.post(BASE, json=d).json()["data"]["id"] for d in [data, other]]
    assert client.post(BASE, json=data).status_code == 409
    monkeypatch.setattr(study_meetings, "accessible_org_ids", lambda uid: {data["class_id"]})
    result = client.post(BASE + "/search", json={"keyword": token, "year": "2027", "revisit": True,
                                                "region_id": "region" + token})
    assert result.headers["cache-control"] == "no-store"
    items = result.json()["data"]
    assert items["total"] == len(items["classes"]) == 1
    assert items["items"][0]["revisit_on"] == "2027-02-28"
    assert "body" not in items["items"][0]
    assert client.post(BASE + "/search", json={"class_id": other["class_id"]}).json()["data"]["total"] == 0
    assert client.post(BASE, json=other).status_code == 403
    assert client.get(f"{BASE}/{bid}").status_code == 404
    assert client.put(f"{BASE}/{bid}", json={**data, "revision": 1}).status_code == 404
    url = f"{BASE}/{aid}"
    assert client.put(url, json={**other, "revision": 1}).status_code == 403
    change = {**data, "revision": 1, "revisit_text": "回访原文"}
    assert client.put(url, json=change).status_code == 200
    assert client.put(url, json=change).status_code == 409
    saved = client.get(url).json()["data"]
    assert saved["revision"] == 2 and saved["revisit_text"] == "回访原文"
    logs = fetch_all("SELECT action,after_json FROM audit_logs WHERE resource_type='excellent_reflection' "
                     "AND resource_id=?", (str(aid),))
    assert {r["action"] for r in logs} == {"reflection.create", "reflection.read", "reflection.update"}
    assert all(list(json.loads(r["after_json"])) == ["revision"] for r in logs)
    assert "0078_reflection_library.sql" not in run_migrations()
    assert fetch_one("SELECT body FROM excellent_reflections WHERE id=?", (aid,))["body"] == data["body"]


def test_archive_requires_correct_permission(library):
    client, data, _ = library
    app.dependency_overrides[auth.current_user] = lambda: {"id": 1, "permissions": ["plans:read"]}
    try:
        assert client.post(BASE, json=data).status_code == 403
        assert client.post(BASE + "/search", json={}).status_code == 403
        assert client.get(BASE + "/1").status_code == 403
    finally:
        app.dependency_overrides.pop(auth.current_user)


def test_reject_media_and_invalid_text(library):
    client, data, _ = library
    for patch in [{"body": "   "}, {"img": "photo"}, {"body": "data:image/png;base64,abcd"},
                  {"revisit_text": "<img src='photo'>"}, {"title": "![](photo.png)"},
                  {"body": "A" * 512}, {"shared_on": "2025-02-29"}, {"body": "1" + "3" * 10}]:
        assert client.post(BASE, json={**data, **patch}).status_code == 422
    assert client.post(BASE, files={"photo": ("demo.png", b"PNG")}).status_code == 422
    assert not fetch_one("SELECT id FROM excellent_reflections WHERE class_id=?", (data["class_id"],))
