import os
import uuid
from pathlib import Path

import psycopg
import pytest

os.environ.setdefault("TEST_DATABASE_URL", "postgresql://desk@localhost:5544/desk_test")
os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
os.environ["COOKIE_SECURE"] = "0"
os.environ["DEMO_FAULTS"] = "1"
os.environ["OPS_TOKEN"] = "test-ops"
os.environ.pop("GROQ_API_KEY", None)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
HEADERS = {"X-Requested-With": "practice-desk"}


@pytest.fixture(scope="session", autouse=True)
def fresh_database():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        c.execute("drop schema public cascade; create schema public;")
    from app import db
    db.init(size=6)
    yield


@pytest.fixture(autouse=True)
def reset_throttle():
    """Every test signs up several users from the same test address."""
    from app import auth
    auth._attempts.clear()


@pytest.fixture()
def app_client():
    from fastapi.testclient import TestClient
    from app.main import app
    return lambda: TestClient(app, headers=HEADERS)


def fixture_bytes(rel: str) -> bytes:
    return (FIXTURES / rel).read_bytes()


class World:
    """Two firms. Firm A: owner, accountant assigned to Juniper, accountant with no client, a Juniper client user.
    Firm B: owner with one workspace."""

    def __init__(self, make):
        tag = uuid.uuid4().hex[:6]
        self.owner = make()
        me = self.signup(self.owner, f"owner-{tag}@a.test", "Firm A")
        self.firm = me["firms"][0]["id"]
        self.juniper = self.owner.post(f"/api/firms/{self.firm}/workspaces", json={"name": "Juniper"}).json()["id"]
        self.meridian = self.owner.post(f"/api/firms/{self.firm}/workspaces", json={"name": "Meridian"}).json()["id"]
        self.accountant = self.invited(make, f"acc-{tag}@a.test", "accountant", self.juniper)
        self.unassigned = self.invited(make, f"free-{tag}@a.test", "accountant", None)
        self.client_user = self.invited(make, f"client-{tag}@a.test", "client", self.juniper)
        self.other = make()
        other_me = self.signup(self.other, f"other-{tag}@b.test", "Firm A")  # same firm name, different firm
        self.other_firm = other_me["firms"][0]["id"]
        self.other_ws = self.other.post(f"/api/firms/{self.other_firm}/workspaces", json={"name": "Cedar"}).json()["id"]

    @staticmethod
    def signup(client, email, firm_name=None, invite=None):
        r = client.post("/api/signup", json={"name": email.split("@")[0], "email": email, "password": "correct-horse-1",
                                             "firm_name": firm_name, "invite": invite})
        assert r.status_code == 200, r.text
        return r.json()

    def invited(self, make, email, role, ws):
        token = self.owner.post(f"/api/firms/{self.firm}/invites",
                                json={"email": email, "role": role, "workspace_id": ws}).json()["token"]
        c = make()
        self.signup(c, email, invite=token)
        return c


@pytest.fixture()
def world(app_client):
    return World(app_client)


def wait_ready(client, ws, doc_ids, run_worker=True, limit=40):
    """Runs the worker in-process until the given documents leave the queue."""
    from app import worker
    for _ in range(limit):
        docs = {d["id"]: d for d in client.get(f"/api/ws/{ws}/documents").json()["documents"]}
        if all(docs[i]["status"] in ("ready", "failed") for i in doc_ids):
            return docs
        d = worker.claim() if run_worker else None
        if d:
            worker.process(d)
        else:
            import psycopg as _p  # make queued retries due now instead of waiting for the back-off
            with _p.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
                c.execute("update documents set run_after = now() where status = 'queued'")
    raise AssertionError("documents did not finish")
