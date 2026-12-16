"""Creates the demo firms, people and client workspaces, then uploads the demo files through the
normal upload path; the worker processes them like any other upload. Safe to run twice.

    SEED_PASSWORD=... python -m app.seed
"""
import os
import sys
from pathlib import Path

from . import db
from .access import Access
from .auth import hash_password
from .documents import save_upload

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

FIRMS = [
    {"name": "Harbour & Finch", "people": [("owner@harbourfinch.test", "Mira Shah", "owner"),
                                           ("asha@harbourfinch.test", "Asha Rao", "accountant"),
                                           ("dev@harbourfinch.test", "Dev Malik", "accountant")],
     "workspaces": [("Juniper Transit", "01_Juniper_Transit", ["asha@harbourfinch.test"]),
                    ("Meridian Venue Works", "02_Meridian_Venue_Works", ["asha@harbourfinch.test"]),
                    ("Sandbox", None, ["dev@harbourfinch.test"])],
     "clients": [("accounts@junipertransit.test", "Juniper Accounts", "Juniper Transit")]},
    {"name": "Lakeside Ledger", "people": [("owner@lakesideledger.test", "Ravi Iyer", "owner")],
     "workspaces": [("Cedar Fulfilment", "03_Cedar_Fulfilment", [])],
     "clients": []},
]


def user(c, email: str, name: str, password_hash: str):
    row = c.execute("select id from users where email = %s", (email,)).fetchone()
    return row["id"] if row else c.execute("insert into users (email, name, password_hash) values (%s, %s, %s) returning id",
                                           (email, name, password_hash)).fetchone()["id"]


def seed_firm(spec: dict, password_hash: str) -> list[tuple[Access, Path]]:
    """Returns the uploads still to do, so files are sent after the people and workspaces exist."""
    uploads = []
    with db.conn() as c, c.transaction():
        if c.execute("select 1 from firms where name = %s", (spec["name"],)).fetchone():
            print(f"{spec['name']}: already there, skipped")
            return []
        firm = c.execute("insert into firms (name) values (%s) returning id", (spec["name"],)).fetchone()["id"]
        ids = {}
        for email, name, role in spec["people"]:
            ids[email] = user(c, email, name, password_hash)
            c.execute("insert into firm_members (firm_id, user_id, role) values (%s, %s, %s)", (firm, ids[email], role))
        owner = ids[spec["people"][0][0]]
        spaces = {}
        for name, folder, accountants in spec["workspaces"]:
            ws = c.execute("insert into workspaces (firm_id, name) values (%s, %s) returning id", (firm, name)).fetchone()["id"]
            spaces[name] = ws
            for email in accountants:
                c.execute("insert into workspace_members (workspace_id, firm_id, user_id, role) values (%s, %s, %s, 'accountant')",
                          (ws, firm, ids[email]))
            if folder:
                access = Access(firm_id=firm, firm_name=spec["name"], workspace_id=ws, workspace_name=name,
                                user_id=owner, role="admin")
                uploads += [(access, f) for f in sorted((FIXTURES / folder).iterdir()) if f.suffix in (".pdf", ".png", ".jpg")]
        for email, name, workspace in spec["clients"]:
            c.execute("insert into workspace_members (workspace_id, firm_id, user_id, role) values (%s, %s, %s, 'client')",
                      (spaces[workspace], firm, user(c, email, name, password_hash)))
    print(f"{spec['name']}: {len(spec['people']) + len(spec['clients'])} people, {len(spec['workspaces'])} workspaces")
    return uploads


def main() -> None:
    password = os.getenv("SEED_PASSWORD")
    if not password or len(password) < 8:
        sys.exit("Set SEED_PASSWORD (8 or more characters) for the demo users.")
    db.init(size=2)
    password_hash = hash_password(password)
    for spec in FIRMS:
        for access, path in seed_firm(spec, password_hash):
            r = save_upload(access, access.user_id, path.name, path.read_bytes())
            print(f"  {access.workspace_name}: {path.name} -> {r.get('status') or r['error']['code']}")
    print("Uploads are queued; the worker processes them.")


if __name__ == "__main__":
    main()
