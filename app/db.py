"""Postgres access: one pool, rows come back as dicts."""
import os
from pathlib import Path

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

pool: ConnectionPool | None = None


def init(url: str | None = None, size: int = 5, app_name: str = "practice-desk-web") -> None:
    global pool
    url = url or os.environ["DATABASE_URL"]
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute((Path(__file__).parent / "schema.sql").read_text())
    pool = ConnectionPool(url, min_size=1, max_size=size, open=True,
                          kwargs={"row_factory": dict_row, "autocommit": True, "application_name": app_name},
                          configure=register_vector)


def conn():
    """Use as `with db.conn() as c:`; wrap writes that belong together in `with c.transaction():`."""
    return pool.connection()


def all(sql: str, params=None) -> list[dict]:
    with conn() as c:
        return c.execute(sql, params).fetchall()


def one(sql: str, params=None) -> dict | None:
    with conn() as c:
        return c.execute(sql, params).fetchone()


def run(sql: str, params=None) -> int:
    with conn() as c:
        return c.execute(sql, params).rowcount
