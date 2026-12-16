"""The one place that decides who may open a client workspace.

Every client-scoped route is registered on `ws_router`, so the check cannot be forgotten.
A workspace the user may not open gets the same 404 as one that does not exist.
"""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from . import db
from .auth import User, current_user

NOT_FOUND = "Client workspace not found."


class Access(BaseModel):
    firm_id: UUID
    firm_name: str
    workspace_id: UUID
    workspace_name: str
    user_id: UUID
    role: str  # 'admin' (firm owner/admin), 'accountant' or 'client'


def workspace_access(ws: UUID, user: User = Depends(current_user)) -> Access:
    row = db.one("""
        select w.id, w.name, w.firm_id, f.name as firm_name, fm.role as firm_role, wm.role as ws_role
        from workspaces w join firms f on f.id = w.firm_id
        left join firm_members fm on fm.firm_id = w.firm_id and fm.user_id = %(u)s
        left join workspace_members wm on wm.workspace_id = w.id and wm.user_id = %(u)s
        where w.id = %(ws)s""", {"u": user.id, "ws": ws})
    if not row:
        raise HTTPException(404, NOT_FOUND)
    if row["firm_role"] in ("owner", "admin"):
        role = "admin"
    elif row["firm_role"] == "accountant" and row["ws_role"] == "accountant":
        role = "accountant"
    elif row["firm_role"] is None and row["ws_role"] == "client":
        role = "client"
    else:
        raise HTTPException(404, NOT_FOUND)
    return Access(firm_id=row["firm_id"], firm_name=row["firm_name"], workspace_id=row["id"],
                  workspace_name=row["name"], user_id=user.id, role=role)


def firm_role(firm: UUID, user: User, allowed=("owner", "admin")) -> str:
    row = db.one("select role from firm_members where firm_id = %s and user_id = %s", (firm, user.id))
    if not row:
        raise HTTPException(404, "Firm not found.")
    if row["role"] not in allowed:
        raise HTTPException(403, "Only the firm owner or an admin can do this.")
    return row["role"]


ws_router = APIRouter(prefix="/api/ws/{ws}", dependencies=[Depends(workspace_access)])


@ws_router.get("")
def workspace_info(a: Access = Depends(workspace_access)):
    return a.model_dump()
