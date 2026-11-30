"""Test fixtures.

The tests use their own databases (bzt_central, bzt_node_a, bzt_node_b) so the
demo data is never touched. Set the MariaDB account used for testing with:
    set TEST_DB_USER=root
    set TEST_DB_PASSWORD=your_root_password
"""
import os
import sys

import pymysql
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bazaarnet.app import create_app                    # noqa: E402
from bazaarnet.config import NodeConfig, Settings       # noqa: E402
from bazaarnet.db import Database                        # noqa: E402

HOST = os.environ.get("TEST_DB_HOST", "127.0.0.1")
PORT = int(os.environ.get("TEST_DB_PORT", 3306))
USER = os.environ.get("TEST_DB_USER", "root")
PASSWORD = os.environ.get("TEST_DB_PASSWORD", "")
NAMES = {"central": "bzt_central", "node_a": "bzt_node_a", "node_b": "bzt_node_b"}
PASSWORD_OK = "Secret123"


def make_settings(overrides=None) -> Settings:
    nodes = {n: NodeConfig(n, HOST, PORT, USER, PASSWORD, db) for n, db in NAMES.items()}
    for name, port in (overrides or {}).items():
        nodes[name] = NodeConfig(name, HOST, port, USER, PASSWORD, NAMES[name])
    return Settings("127.0.0.1", 5000, False, 120, 3, nodes)


def _root_conn(db=None):
    return pymysql.connect(host=HOST, port=PORT, user=USER, password=PASSWORD,
                           database=db, autocommit=True, charset="utf8mb4")


@pytest.fixture(scope="session", autouse=True)
def test_databases():
    """Create the test databases once from database/schema.sql."""
    with open(os.path.join(ROOT, "database", "schema.sql"), encoding="utf-8") as fh:
        sql = fh.read()
    for real, test in (("bazaar_central", "bzt_central"), ("bazaar_node_a", "bzt_node_a"),
                       ("bazaar_node_b", "bzt_node_b")):
        sql = sql.replace(real, test)
    sql = "".join(ln for ln in sql.splitlines(True) if not ln.strip().startswith("--"))
    statements = [s.strip() for s in sql.split(";\n") if s.strip()]
    statements = [s for s in statements if "bazaar_app" not in s and "FLUSH" not in s]
    conn = _root_conn()
    with conn.cursor() as cur:
        for db in NAMES.values():
            cur.execute(f"DROP DATABASE IF EXISTS {db}")
        for s in statements:
            cur.execute(s.rstrip(";"))
    conn.close()
    yield


@pytest.fixture(autouse=True)
def clean_tables():
    """Every test starts with empty data tables (reference data is kept)."""
    conn = _root_conn()
    with conn.cursor() as cur:
        cur.execute("XA RECOVER")
        for row in cur.fetchall():
            data = row[3].decode() if isinstance(row[3], bytes) else row[3]
            gl = int(row[1])
            cur.execute("XA ROLLBACK %s, %s", (data[:gl], data[gl:]))
        cur.execute("SET FOREIGN_KEY_CHECKS = 0")
        for node in ("bzt_node_a", "bzt_node_b"):
            for t in ("transactions", "deposits", "inventory_log", "items", "accounts"):
                cur.execute(f"TRUNCATE {node}.{t}")
        for t in ("sessions", "xa_log", "user_directory"):
            cur.execute(f"TRUNCATE bzt_central.{t}")
        cur.execute("SET FOREIGN_KEY_CHECKS = 1")
    conn.close()
    yield


@pytest.fixture
def settings():
    return make_settings()


@pytest.fixture
def db(settings):
    return Database(settings)


@pytest.fixture
def app(settings):
    app = create_app(settings)
    app.config["TESTING"] = True
    return app


class ApiClient:
    """Small helper that speaks the BZN/1.0 protocol through Flask's test client."""

    def __init__(self, app):
        self.http = app.test_client()
        self.token = None
        self.user = None

    def call(self, method, path, json=None, expect=None):
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        resp = self.http.open("/api/v1" + path, method=method, json=json, headers=headers)
        body = resp.get_json()
        if expect is not None:
            assert body["code"] == expect, body
        return resp.status_code, body

    def register(self, username, region="Cairo", password=PASSWORD_OK):
        return self.call("POST", "/auth/register", {
            "username": username, "email": f"{username}@test.com", "password": password,
            "full_name": username.title(), "region": region})

    def login(self, username, password=PASSWORD_OK):
        status, body = self.call("POST", "/auth/login",
                                 {"username": username, "password": password})
        if body["status"] == "OK":
            self.token = body["data"]["token"]
            self.user = body["data"]["user"]
        return status, body

    def signup(self, username, region="Cairo", cash=0):
        self.register(username, region)
        self.login(username)
        if cash:
            self.call("POST", "/account/deposit", {"amount": cash}, expect="OK")
        return self

    def add_item(self, title="Test item", price=100, quantity=1, category_id=1):
        _, body = self.call("POST", "/items", {"title": title, "description": "desc",
                                               "category_id": category_id, "price": price,
                                               "quantity": quantity}, expect="CREATED")
        return body["data"]

    def balance(self):
        return self.call("GET", "/account")[1]["data"]["balance"]


@pytest.fixture
def client_factory(app):
    return lambda: ApiClient(app)
