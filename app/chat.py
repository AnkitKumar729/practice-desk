"""Chats belong to one user in one client workspace, so switching client never carries context over."""
import json
from uuid import UUID

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from . import answer as answering
from . import db, retrieve
from .access import Access, ws_router, workspace_access


class AskIn(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    document_id: UUID | None = None


def own_chat(a: Access, chat: UUID) -> dict:
    row = db.one("select * from chats where id = %s and workspace_id = %s and firm_id = %s and user_id = %s",
                 (chat, a.workspace_id, a.firm_id, a.user_id))
    if not row:
        raise HTTPException(404, "Chat not found.")
    return row


@ws_router.get("/chats")
def chats(a: Access = Depends(workspace_access)):
    return db.all("""select id, title, created_at from chats where workspace_id = %s and firm_id = %s and user_id = %s
                     order by created_at desc limit 50""", (a.workspace_id, a.firm_id, a.user_id))


@ws_router.post("/chats", status_code=201)
def new_chat(a: Access = Depends(workspace_access)):
    return db.one("insert into chats (firm_id, workspace_id, user_id) values (%s, %s, %s) returning id, title, created_at",
                  (a.firm_id, a.workspace_id, a.user_id))


@ws_router.get("/chats/{chat}")
def get_chat(chat: UUID, a: Access = Depends(workspace_access)):
    c = own_chat(a, chat)
    c["messages"] = db.all("select id, role, content, created_at from messages where chat_id = %s and workspace_id = %s order by id",
                           (chat, a.workspace_id))
    return c


@ws_router.post("/chats/{chat}/ask")
def ask(chat: UUID, body: AskIn, a: Access = Depends(workspace_access)):
    own_chat(a, chat)
    if body.document_id and not db.one("select 1 from documents where id = %s and workspace_id = %s and firm_id = %s",
                                       (body.document_id, a.workspace_id, a.firm_id)):
        raise HTTPException(404, "Document not found in this client workspace.")
    turns = db.all("""select role, content from messages where chat_id = %s and workspace_id = %s order by id desc limit 4""",
                   (chat, a.workspace_id))[::-1]
    history = [{"question": q["content"]["question"], "answer": r["content"]["answer"]}
               for q, r in zip(turns[::2], turns[1::2]) if q["role"] == "user" and r["role"] == "assistant"]
    result = answering.answer(a.firm_id, a.workspace_id, body.question.strip(), body.document_id, history)
    pending = db.one("""select count(*) as n from documents where workspace_id = %s and firm_id = %s
                        and status in ('queued','processing')""", (a.workspace_id, a.firm_id))["n"]
    result["not_included"] = pending
    with db.conn() as c, c.transaction():
        c.execute("insert into messages (chat_id, firm_id, workspace_id, role, content) values (%s, %s, %s, 'user', %s)",
                  (chat, a.firm_id, a.workspace_id, json.dumps({"question": body.question.strip(),
                                                                 "document_id": str(body.document_id or "") or None})))
        c.execute("insert into messages (chat_id, firm_id, workspace_id, role, content) values (%s, %s, %s, 'assistant', %s)",
                  (chat, a.firm_id, a.workspace_id, json.dumps(result, default=str)))
        c.execute("update chats set title = coalesce(title, %s) where id = %s", (body.question.strip()[:80], chat))
    return result


@ws_router.get("/search")
def search(q: str, document_id: UUID | None = None, a: Access = Depends(workspace_access)):
    """Ranked evidence without the language model."""
    with db.conn() as c:
        return {"query": q, "evidence": retrieve.evidence(c, a.firm_id, a.workspace_id, q, document_id)}
