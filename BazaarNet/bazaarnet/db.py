"""Data-access layer: connections to the distributed database sites.

The application server is the only component that talks to the database
sites. Every request opens short-lived connections to the sites it needs,
so each site can be on a different machine.
"""
from contextlib import contextmanager

import pymysql
import pymysql.cursors

from .protocol import ApiError


class Database:
    def __init__(self, settings):
        self.settings = settings
        self._region_map = None

    # ------------------------------------------------------------ connections
    def connect(self, node: str, autocommit: bool = False):
        cfg = self.settings.nodes.get(node)
        if cfg is None:
            raise ApiError("NOT_FOUND", f"Unknown database node '{node}'", 404)
        try:
            conn = pymysql.connect(
                host=cfg.host, port=cfg.port, user=cfg.user, password=cfg.password,
                database=cfg.database, charset="utf8mb4", autocommit=autocommit,
                cursorclass=pymysql.cursors.DictCursor, connect_timeout=5,
            )
        except pymysql.err.OperationalError as exc:
            raise ApiError("NODE_UNAVAILABLE",
                           f"Database node '{node}' is not reachable", 503) from exc
        with conn.cursor() as cur:
            cur.execute("SET SESSION innodb_lock_wait_timeout = %s",
                        (self.settings.lock_wait_timeout,))
            cur.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        return conn

    @contextmanager
    def transaction(self, node: str):
        """Local (single-site) ACID transaction."""
        conn = self.connect(node)
        try:
            with conn.cursor() as cur:
                yield cur
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def query(self, node: str, sql: str, params=None) -> list:
        conn = self.connect(node, autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return list(cur.fetchall())
        finally:
            conn.close()

    def query_one(self, node: str, sql: str, params=None):
        rows = self.query(node, sql, params)
        return rows[0] if rows else None

    # ------------------------------------------------------------ allocation
    def region_map(self) -> dict:
        """Region -> node allocation catalog (cached from the central site)."""
        if self._region_map is None:
            rows = self.query("central", "SELECT region, node_name FROM region_node_map")
            self._region_map = {r["region"]: r["node_name"] for r in rows}
        return self._region_map

    def node_for_region(self, region: str) -> str:
        node = self.region_map().get(region)
        if node is None:
            raise ApiError("VALIDATION_ERROR", f"Unknown region '{region}'", 400)
        return node

    def health(self) -> dict:
        status = {}
        for node in self.settings.nodes:
            try:
                self.query(node, "SELECT 1 AS ok")
                status[node] = "UP"
            except ApiError:
                status[node] = "DOWN"
        return status
