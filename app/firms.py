"""Firm administration: client workspaces, members, assignments and invites."""
import secrets
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from . import db
from .access import firm_role
from .auth import User, current_user, join_with_invite, token_hash

router = APIRouter(prefix="/api")


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class AssignIn(BaseModel):
    workspace_id: UUID
    user_id: UUID


class InviteIn(BaseModel):
    email: str = Field(min_length=3, max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    role: str = Field(pattern="^(admin|accountant|client)$")
    workspace_id: UUID | None = None


def firm_workspace(firm: UUID, ws: UUID) -> None:
    if not db.one("select 1 from workspaces where id = %s and firm_id = %s", (ws, firm)):
        raise HTTPException(404, "Client workspace not found.")


@router.post("/firms/{firm}/workspaces", status_code=201)
def create_workspace(firm: UUID, body: WorkspaceIn, user: User = Depends(current_user)):
    firm_role(firm, user)
    return db.one("insert into workspaces (firm_id, name) values (%s, %s) returning id, name, firm_id",
                  (firm, body.name.strip()))


@router.get("/firms/{firm}/members")
def members(firm: UUID, user: User = Depends(current_user)):
    firm_role(firm, user)
    people = db.all("""select u.id, u.name, u.email, m.role from firm_members m join users u on u.id = m.user_id
                       where m.firm_id = %s order by u.name""", (firm,))
    clients = db.all("""select u.id, u.name, u.email, 'client' as role from workspace_members wm join users u on u.id = wm.user_id
                        where wm.firm_id = %s and wm.role = 'client' order by u.name""", (firm,))
    workspaces = db.all("select id, name from workspaces where firm_id = %s order by name", (firm,))
    assignments = db.all("select workspace_id, user_id, role from workspace_members where firm_id = %s", (firm,))
    return {"people": people + clients, "workspaces": workspaces, "assignments": assignments}


@router.put("/firms/{firm}/assignments")
def assign(firm: UUID, body: AssignIn, user: User = Depends(current_user)):
    firm_role(firm, user)
    firm_workspace(firm, body.workspace_id)
    if not db.one("select 1 from firm_members where firm_id = %s and user_id = %s and role = 'accountant'", (firm, body.user_id)):
        raise HTTPException(400, "Only accountants of this firm can be assigned to a client.")
    db.run("""insert into workspace_members (workspace_id, firm_id, user_id, role) values (%s, %s, %s, 'accountant')
              on conflict (workspace_id, user_id) do nothing""", (body.workspace_id, firm, body.user_id))
    return {"ok": True}


@router.delete("/firms/{firm}/assignments")
def unassign(firm: UUID, body: AssignIn, user: User = Depends(current_user)):
    firm_role(firm, user)
    db.run("delete from workspace_members where firm_id = %s and workspace_id = %s and user_id = %s and role = 'accountant'",
           (firm, body.workspace_id, body.user_id))
    return {"ok": True}


@router.post("/firms/{firm}/invites", status_code=201)
def create_invite(firm: UUID, body: InviteIn, user: User = Depends(current_user)):
    firm_role(firm, user)
    if body.role == "client" and not body.workspace_id:
        raise HTTPException(400, "A client user must be invited to one client workspace.")
    if body.workspace_id:
        firm_workspace(firm, body.workspace_id)
    token = secrets.token_urlsafe(24)
    db.run("""insert into invites (token_hash, firm_id, workspace_id, email, role, created_by, expires_at)
              values (%s, %s, %s, %s, %s, %s, now() + interval '7 days')""",
           (token_hash(token), firm, body.workspace_id, body.email.strip().lower(), body.role, user.id))
    return {"token": token, "path": f"/invite/{token}", "expires_in_days": 7}


@router.get("/invites/{token}")
def view_invite(token: str):
    row = db.one("""select i.email, i.role, f.name as firm_name, w.name as workspace_name from invites i
                    join firms f on f.id = i.firm_id left join workspaces w on w.id = i.workspace_id
                    where i.token_hash = %s and i.used_at is null and i.expires_at > now()""", (token_hash(token),))
    if not row:
        raise HTTPException(404, "This invite link is invalid, used or expired.")
    return row


@router.post("/invites/{token}")
def accept_invite(token: str, user: User = Depends(current_user)):
    with db.conn() as c, c.transaction():
        invite = c.execute("""select * from invites where token_hash = %s and used_at is null and expires_at > now()
                              for update""", (token_hash(token),)).fetchone()
        if not invite or invite["email"] != user.email:
            raise HTTPException(404, "This invite link is invalid, used, expired, or for another email.")
        join_with_invite(c, invite, user.id)
    return {"ok": True}
