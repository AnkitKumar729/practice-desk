"""Firm and client isolation. Every client-scoped route is checked automatically."""
import re
import uuid

from app.main import app

FAKE = {"doc": str(uuid.uuid4()), "chat": str(uuid.uuid4()), "page_no": "1", "chunk_id": "1"}


def ws_routes():
    """Every mounted client-scoped route, read from the app itself so a new route cannot be missed."""
    for path, ops in app.openapi()["paths"].items():
        if path.startswith("/api/ws/{ws}"):
            for method in ops:
                yield method.upper(), path


def call(client, method, path, ws):
    url = re.sub(r"\{(\w+)\}", lambda m: ws if m.group(1) == "ws" else FAKE[m.group(1)], path)
    kwargs = {}
    if path.endswith("/documents") and method == "POST":
        kwargs["files"] = [("files", ("a.pdf", b"%PDF-1.4 test"))]
    elif path.endswith("/ask"):
        kwargs["json"] = {"question": "who supplied steel?"}
    elif path.endswith("/search"):
        url += "?q=steel"
    return client.request(method, url, **kwargs)


def test_every_workspace_route_is_guarded(world, app_client):
    routes = list(ws_routes())
    assert len(routes) >= 12
    anonymous = app_client()
    for method, path in routes:
        assert call(anonymous, method, path, world.juniper).status_code == 401, path
        for outsider in (world.unassigned, world.other, world.client_user):
            ws = world.meridian if outsider is world.client_user else world.juniper
            r = call(outsider, method, path, ws)
            assert r.status_code == 404, (path, r.status_code, r.text)
            assert r.json()["error"]["message"] == "Client workspace not found."


def test_members_see_only_their_workspaces(world):
    names = lambda c: sorted(w["name"] for w in c.get("/api/me").json()["workspaces"])
    assert names(world.owner) == ["Juniper", "Meridian"]
    assert names(world.accountant) == ["Juniper"]
    assert names(world.unassigned) == []
    assert names(world.client_user) == ["Juniper"]
    assert names(world.other) == ["Cedar"]
    assert world.accountant.get(f"/api/ws/{world.juniper}").json()["role"] == "accountant"
    assert world.client_user.get(f"/api/ws/{world.juniper}").json()["role"] == "client"


def test_same_firm_name_does_not_join_that_firm(world):
    assert world.other_firm != world.firm
    assert world.other.get(f"/api/firms/{world.firm}/members").status_code == 404


def test_only_owner_or_admin_manages_the_firm(world):
    assert world.accountant.post(f"/api/firms/{world.firm}/workspaces", json={"name": "X"}).status_code == 403
    assert world.client_user.post(f"/api/firms/{world.firm}/invites",
                                  json={"email": "x@a.test", "role": "accountant"}).status_code == 404


def test_assignment_grants_and_removes_access(world):
    members = world.owner.get(f"/api/firms/{world.firm}/members").json()["people"]
    free = next(p for p in members if p["email"].startswith("free-"))
    body = {"workspace_id": world.meridian, "user_id": free["id"]}
    assert world.owner.put(f"/api/firms/{world.firm}/assignments", json=body).status_code == 200
    assert world.unassigned.get(f"/api/ws/{world.meridian}").status_code == 200
    assert world.owner.request("DELETE", f"/api/firms/{world.firm}/assignments", json=body).status_code == 200
    assert world.unassigned.get(f"/api/ws/{world.meridian}").status_code == 404


def test_invite_is_single_use_and_email_bound(world, app_client):
    token = world.owner.post(f"/api/firms/{world.firm}/invites",
                             json={"email": "late@a.test", "role": "accountant"}).json()["token"]
    stranger = app_client()
    r = stranger.post("/api/signup", json={"name": "x", "email": "wrong@a.test", "password": "correct-horse-1", "invite": token})
    assert r.status_code == 400
    ok = app_client()
    assert ok.post("/api/signup", json={"name": "x", "email": "late@a.test", "password": "correct-horse-1",
                                        "invite": token}).status_code == 200
    again = app_client()
    assert again.post("/api/signup", json={"name": "y", "email": "late2@a.test", "password": "correct-horse-1",
                                           "invite": token}).status_code == 400


def test_writes_need_the_same_site_header(app_client):
    from fastapi.testclient import TestClient
    bare = TestClient(app)
    assert bare.post("/api/login", json={"email": "a@b.c", "password": "x"}).status_code == 403


def test_ids_from_another_workspace_are_not_found(world):
    from conftest import fixture_bytes
    up = world.owner.post(f"/api/ws/{world.meridian}/documents",
                          files=[("files", ("inv.pdf", fixture_bytes("04_OCR_And_Recovery/01_text_invoice.pdf")))]).json()
    doc = up["documents"][0]["document_id"]
    assert world.owner.get(f"/api/ws/{world.meridian}/documents/{doc}").status_code == 200
    for path in (f"/documents/{doc}", f"/documents/{doc}/original", f"/documents/{doc}/export.json",
                 f"/documents/{doc}/pages/1/image"):
        assert world.owner.get(f"/api/ws/{world.juniper}{path}").status_code == 404, path
    assert world.owner.post(f"/api/ws/{world.juniper}/documents/{doc}/retry").status_code == 409
    chat = world.accountant.post(f"/api/ws/{world.juniper}/chats").json()["id"]
    assert world.owner.get(f"/api/ws/{world.juniper}/chats/{chat}").status_code == 404  # chats are personal
    assert world.accountant.post(f"/api/ws/{world.juniper}/chats/{chat}/ask",
                                 json={"question": "steel?", "document_id": doc}).status_code == 404


def test_repeated_wrong_passwords_are_throttled(world, app_client):
    c = app_client()
    codes = [c.post("/api/login", json={"email": "nobody@a.test", "password": "wrong-password"}).status_code for _ in range(11)]
    assert codes[:10] == [401] * 10 and codes[10] == 429
