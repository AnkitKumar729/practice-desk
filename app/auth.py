"""Sign-up, login and sessions. Sign-up always makes a new firm unless an invite is used."""
import hashlib
import hmac
import os
import secrets
import time
from collections import defaultdict, deque
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import db

router = APIRouter(prefix="/api")
COOKIE = "pd_session"
SESSION_DAYS = 7
SECURE_COOKIE = os.getenv("COOKIE_SECURE", "1") == "1"


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    _, salt, digest = stored.split("$")
    test = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(test.hex(), digest)


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


class User(BaseModel):
    id: UUID
    email: str
    name: str


def current_user(pd_session: str | None = Cookie(default=None)) -> User:
    if not pd_session:
        raise HTTPException(401, "Please log in.")
    row = db.one("""select u.id, u.email, u.name from sessions s join users u on u.id = s.user_id
                    where s.token_hash = %s and s.expires_at > now()""", (token_hash(pd_session),))
    if not row:
        raise HTTPException(401, "Your session has ended. Please log in again.")
    return User(**row)


def start_session(response: Response, user_id) -> None:
    token = secrets.token_urlsafe(32)
    db.run("insert into sessions (token_hash, user_id, expires_at) values (%s, %s, now() + %s * interval '1 day')",
           (token_hash(token), user_id, SESSION_DAYS))
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True,
                        secure=SECURE_COOKIE, samesite="lax", path="/")


# shortcut: in-memory login throttle, only correct with one web process; move to Postgres or Redis when scaling web out.
_attempts: dict[str, deque] = defaultdict(deque)


def throttle(key: str, limit: int = 10, window: int = 600) -> None:
    now, q = time.time(), _attempts[key]
    while q and q[0] < now - window:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(429, "Too many attempts. Try again in a few minutes.")
    q.append(now)


class SignupIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    email: str = Field(min_length=3, max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=200)
    firm_name: str | None = Field(default=None, max_length=120)
    invite: str | None = None


class LoginIn(BaseModel):
    email: str
    password: str


@router.post("/signup")
def signup(body: SignupIn, request: Request, response: Response):
    throttle("signup:" + (request.client.host if request.client else "?"), limit=20)
    email = body.email.strip().lower()
    with db.conn() as c, c.transaction():
        invite = None
        if body.invite:
            invite = c.execute("""select * from invites where token_hash = %s and used_at is null
                                  and expires_at > now() for update""", (token_hash(body.invite),)).fetchone()
            if not invite or invite["email"] != email:
                raise HTTPException(400, "This invite link is invalid, used, expired, or for another email.")
        elif not body.firm_name:
            raise HTTPException(400, "Enter a name for your practice.")
        if c.execute("select 1 from users where email = %s", (email,)).fetchone():
            raise HTTPException(409, "An account with this email already exists. Log in instead.")
        user = c.execute("insert into users (email, name, password_hash) values (%s, %s, %s) returning id",
                         (email, body.name.strip(), hash_password(body.password))).fetchone()
        if invite:
            join_with_invite(c, invite, user["id"])
        else:
            firm = c.execute("insert into firms (name) values (%s) returning id", (body.firm_name.strip(),)).fetchone()
            c.execute("insert into firm_members (firm_id, user_id, role) values (%s, %s, 'owner')", (firm["id"], user["id"]))
    start_session(response, user["id"])
    return me(User(id=user["id"], email=email, name=body.name.strip()))


def join_with_invite(c, invite: dict, user_id) -> None:
    if invite["role"] == "client":
        c.execute("""insert into workspace_members (workspace_id, firm_id, user_id, role) values (%s, %s, %s, 'client')
                     on conflict (workspace_id, user_id) do nothing""", (invite["workspace_id"], invite["firm_id"], user_id))
    else:
        c.execute("""insert into firm_members (firm_id, user_id, role) values (%s, %s, %s)
                     on conflict (firm_id, user_id) do nothing""", (invite["firm_id"], user_id, invite["role"]))
        if invite["workspace_id"]:
            c.execute("""insert into workspace_members (workspace_id, firm_id, user_id, role) values (%s, %s, %s, 'accountant')
                         on conflict (workspace_id, user_id) do nothing""", (invite["workspace_id"], invite["firm_id"], user_id))
    c.execute("update invites set used_at = now() where token_hash = %s", (invite["token_hash"],))


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response):
    email = body.email.strip().lower()
    throttle(f"login:{email}:{request.client.host if request.client else '?'}")
    row = db.one("select id, email, name, password_hash from users where email = %s", (email,))
    if not row or not check_password(body.password, row["password_hash"]):
        raise HTTPException(401, "Wrong email or password.")
    start_session(response, row["id"])
    return me(User(**row))


@router.post("/logout")
def logout(response: Response, pd_session: str | None = Cookie(default=None)):
    if pd_session:
        db.run("delete from sessions where token_hash = %s", (token_hash(pd_session),))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(user: User = Depends(current_user)):
    """The user, their firms and the client workspaces they can open."""
    firms = db.all("""select f.id, f.name, m.role from firm_members m join firms f on f.id = m.firm_id
                      where m.user_id = %s order by f.name""", (user.id,))
    workspaces = db.all("""
        select w.id, w.name, w.firm_id, f.name as firm_name,
               case when fm.role in ('owner','admin') then 'admin' else wm.role end as role
        from workspaces w join firms f on f.id = w.firm_id
        left join firm_members fm on fm.firm_id = w.firm_id and fm.user_id = %(u)s
        left join workspace_members wm on wm.workspace_id = w.id and wm.user_id = %(u)s
        where fm.role in ('owner','admin') or (fm.role = 'accountant' and wm.role = 'accountant') or wm.role = 'client'
        order by f.name, w.name""", {"u": user.id})
    return {"user": user.model_dump(), "firms": firms, "workspaces": workspaces}
