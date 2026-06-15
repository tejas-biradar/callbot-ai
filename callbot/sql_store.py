"""SQL-backed GraphStore — durable persistence behind a relational DB (§18, §8.1).

Why this shape. The whole product thesis is sub-second turns, served from the
in-memory GraphRAG graph (`NetworkxGraphStore`). So the SQL backend does NOT move
the hot read path into the database — that would reintroduce per-turn round-trips
and kill the latency budget. Instead it is a **system-of-record / write-through**
backend: reads stay in memory (all the traversal/dedup/categorization logic of the
base class is reused verbatim), and durable commits go to SQL. This is the standard
"cache serves, DB persists" enterprise pattern and keeps the latency invariant.

What it persists (the user-chosen schema):
  - ``callbot_state``  — one row per snapshot key holding the loss-free state
    document (`NetworkxGraphStore.to_state()`), so a reload reconstructs the graph
    exactly.
  - ``callbot_nodes`` / ``callbot_edges`` — the graph projected as normalized rows
    with a JSONB payload, so the account graph is queryable in plain SQL
    (``SELECT dst FROM callbot_edges WHERE snapshot_key=%s AND src=%s AND rel=%s``).

Pluggable across vendors via a tiny dialect shim: **Postgres** (psycopg, JSONB) for
production and **SQLite** (stdlib `sqlite3`, JSON-as-TEXT) for fully-offline tests.
Both speak DB-API 2.0; adding another engine is one `_Dialect`. The `psycopg`
package is imported lazily so this module imports with no driver installed.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from typing import Any, Callable, Optional

from callbot.interfaces import GraphStore
from callbot.registry import register
from callbot.store import NetworkxGraphStore


# ---------------------------------------------------------------------------
# Dialect shim — the only place vendor SQL differs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Dialect:
    name: str
    placeholder: str          # parameter marker: "%s" (pg) | "?" (sqlite)
    json_type: str            # column type for JSON payloads
    json_cast: str            # suffix to coerce a text param into the json type
    connect: Callable[[str], Any]

    def ph(self, n: int = 1) -> str:
        """Return ``n`` comma-joined parameter placeholders."""
        return ", ".join([self.placeholder] * n)


def _connect_postgres(dsn: str) -> Any:
    import psycopg  # lazy: optional dependency (the `postgres` extra)

    return psycopg.connect(dsn)


def _connect_sqlite(dsn: str) -> Any:
    import sqlite3  # stdlib — always available, used for offline tests

    # check_same_thread=False: background lanes (enrichment/extraction) and the
    # end-of-call writeback may touch the store from different threads; a process-
    # level lock (below) serialises actual DB access.
    return sqlite3.connect(dsn or ":memory:", check_same_thread=False)


_DIALECTS: dict[str, _Dialect] = {
    "postgres": _Dialect(
        name="postgres",
        placeholder="%s",
        json_type="JSONB",
        json_cast="::jsonb",
        connect=_connect_postgres,
    ),
    "sqlite": _Dialect(
        name="sqlite",
        placeholder="?",
        json_type="TEXT",
        json_cast="",
        connect=_connect_sqlite,
    ),
}


def _as_obj(val: Any) -> Any:
    """Normalise a JSON column value back into a Python object.

    Postgres JSONB comes back already parsed (dict/list); SQLite returns the
    stored text, which we json.loads. bytes (some drivers) handled too.
    """
    if isinstance(val, (bytes, bytearray)):
        val = val.decode("utf-8")
    if isinstance(val, str):
        return json.loads(val)
    return val


# ---------------------------------------------------------------------------
# SqlGraphStore
# ---------------------------------------------------------------------------


class SqlGraphStore(NetworkxGraphStore):
    """In-memory serving graph (base class) + durable SQL persistence.

    ``snapshot`` / ``load`` are the only overrides: everything the dialogue/session
    code reads (`get_hcp_context`, `products_for_hcp`, `add_barrier`, …) is the
    fast in-memory path inherited unchanged.

    Snapshot keying: durable rows are keyed per rep (the hydrated rep id) so reps
    don't clobber each other — an improvement on the single-file backend. The
    ``path`` argument from `StorePersistence.snapshot/load` is accepted as an
    explicit key override (falls back to the rep id, then ``"default"``).
    """

    def __init__(self, dsn: str, *, dialect: str = "postgres") -> None:
        super().__init__()
        try:
            self._dialect = _DIALECTS[dialect]
        except KeyError as exc:
            raise ValueError(
                f"Unknown SQL dialect {dialect!r}. Supported: {list(_DIALECTS)}."
            ) from exc
        self._dsn = dsn
        self._conn: Any = None
        self._db_lock = threading.Lock()  # serialise DB access across lanes/threads

    # -- connection / schema ------------------------------------------------

    def _connection(self) -> Any:
        if self._conn is None:
            self._conn = self._dialect.connect(self._dsn)
            self._ensure_schema(self._conn)
        return self._conn

    def _ensure_schema(self, conn: Any) -> None:
        d = self._dialect
        ddl = [
            f"""CREATE TABLE IF NOT EXISTS callbot_state (
                    snapshot_key TEXT PRIMARY KEY,
                    state {d.json_type} NOT NULL,
                    updated_at TIMESTAMP
                )""",
            f"""CREATE TABLE IF NOT EXISTS callbot_nodes (
                    snapshot_key TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    kind TEXT,
                    data {d.json_type},
                    PRIMARY KEY (snapshot_key, node_id)
                )""",
            """CREATE TABLE IF NOT EXISTS callbot_edges (
                    snapshot_key TEXT NOT NULL,
                    src TEXT NOT NULL,
                    rel TEXT NOT NULL,
                    dst TEXT NOT NULL,
                    PRIMARY KEY (snapshot_key, src, rel, dst)
                )""",
            "CREATE INDEX IF NOT EXISTS ix_callbot_edges_src "
            "ON callbot_edges (snapshot_key, src, rel)",
        ]
        cur = conn.cursor()
        for stmt in ddl:
            cur.execute(stmt)
        conn.commit()

    def _key(self, override: Optional[str]) -> str:
        if override and not override.endswith(".json"):
            # a real key was passed (the file backend's default is a *.json path,
            # which we ignore here in favour of the per-rep key)
            return override
        rep = getattr(self._rep, "id", None)
        return rep or "default"

    # -- StorePersistence overrides ----------------------------------------

    def snapshot(self, path: Optional[str] = None) -> None:  # noqa: D102
        """Durably commit the full state + queryable graph projection to SQL."""
        key = self._key(path)
        state = self.to_state()
        projection = self.export_graph()  # {"nodes": [...], "edges": [...]}
        d = self._dialect

        with self._db_lock:
            conn = self._connection()
            cur = conn.cursor()

            # 1) loss-free state document (upsert)
            cur.execute(
                f"""INSERT INTO callbot_state (snapshot_key, state, updated_at)
                    VALUES ({d.placeholder}, {d.placeholder}{d.json_cast}, CURRENT_TIMESTAMP)
                    ON CONFLICT (snapshot_key)
                    DO UPDATE SET state = EXCLUDED.state, updated_at = EXCLUDED.updated_at""",
                (key, json.dumps(state, default=str)),
            )

            # 2) normalized, SQL-queryable graph projection (replace key's rows)
            cur.execute(
                f"DELETE FROM callbot_nodes WHERE snapshot_key = {d.placeholder}", (key,)
            )
            cur.execute(
                f"DELETE FROM callbot_edges WHERE snapshot_key = {d.placeholder}", (key,)
            )
            for node in projection["nodes"]:
                cur.execute(
                    f"""INSERT INTO callbot_nodes (snapshot_key, node_id, kind, data)
                        VALUES ({d.placeholder}, {d.placeholder}, {d.placeholder},
                                {d.placeholder}{d.json_cast})""",
                    (key, node["id"], node.get("kind"), json.dumps(node, default=str)),
                )
            for edge in projection["edges"]:
                cur.execute(
                    f"""INSERT INTO callbot_edges (snapshot_key, src, rel, dst)
                        VALUES ({d.placeholder}, {d.placeholder}, {d.placeholder},
                                {d.placeholder})""",
                    (key, edge["source"], edge.get("rel", ""), edge["target"]),
                )

            conn.commit()

    def load(self, path: Optional[str] = None) -> None:  # noqa: D102
        """Restore the in-memory graph from the durable state row for this key."""
        key = self._key(path)
        d = self._dialect
        with self._db_lock:
            conn = self._connection()
            cur = conn.cursor()
            cur.execute(
                f"SELECT state FROM callbot_state WHERE snapshot_key = {d.placeholder}",
                (key,),
            )
            row = cur.fetchone()
        if row is None:
            raise KeyError(f"No snapshot found for key {key!r} in {d.name} store")
        self.from_state(_as_obj(row[0]))

    # -- direct SQL graph query (proves the projection is queryable) --------

    def neighbors(self, src: str, rel: Optional[str] = None,
                  key: Optional[str] = None) -> list[str]:
        """One-hop traversal straight from the SQL projection (not the in-memory graph).

        Demonstrates the durable graph is independently queryable in plain SQL —
        used by analytics/BI that hit the warehouse, not the live turn loop.
        """
        k = self._key(key)
        d = self._dialect
        sql = f"SELECT dst FROM callbot_edges WHERE snapshot_key = {d.placeholder} AND src = {d.placeholder}"
        params: tuple = (k, src)
        if rel is not None:
            sql += f" AND rel = {d.placeholder}"
            params = (k, src, rel)
        with self._db_lock:
            conn = self._connection()
            cur = conn.cursor()
            cur.execute(sql, params)
            return [r[0] for r in cur.fetchall()]

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None


@register("postgres", GraphStore)
class PostgresGraphStore(SqlGraphStore):
    """Postgres-backed durable store (JSONB). Requires the `postgres` extra (psycopg)."""

    def __init__(self, dsn: str) -> None:
        super().__init__(dsn, dialect="postgres")


@register("sqlite", GraphStore)
class SqliteGraphStore(SqlGraphStore):
    """SQLite-backed durable store (stdlib). Zero-setup; used for tests and local runs."""

    def __init__(self, dsn: str = ":memory:") -> None:
        super().__init__(dsn, dialect="sqlite")
