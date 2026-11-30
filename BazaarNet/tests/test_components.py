"""Component (unit) tests: each sub-system is tested on its own."""
import time
from decimal import Decimal

import pymysql
import pytest

from bazaarnet import security, tpc
from bazaarnet.config import load_settings
from bazaarnet.protocol import ApiError
from bazaarnet.services import accounts, items, reports
from bazaarnet.tpc import DistributedTransaction


# ------------------------------------------------------------ security module
def test_ct01_password_hash_is_salted_and_verifiable():
    """CT-01 Password hashing: salted, verifiable, wrong password rejected."""
    h1, h2 = security.hash_password("Secret123"), security.hash_password("Secret123")
    assert h1 != h2 and "Secret123" not in h1
    assert security.verify_password(h1, "Secret123")
    assert not security.verify_password(h1, "secret123")


def test_ct02_tokens_are_random_and_only_hash_stored():
    """CT-02 Session tokens are random 256-bit values; the stored form is a SHA-256 hash."""
    t1, t2 = security.new_token(), security.new_token()
    assert t1 != t2 and len(t1) >= 43
    assert len(security.token_hash(t1)) == 64 and security.token_hash(t1) != t1


@pytest.mark.parametrize("value,ok", [("ahmed_1", True), ("ab", False), ("a b", False),
                                      ("x" * 31, False), ("robert'); DROP", False)])
def test_ct03_username_validation(value, ok):
    """CT-03 Username validation."""
    if ok:
        assert security.v_username(value) == value
    else:
        with pytest.raises(ApiError):
            security.v_username(value)


@pytest.mark.parametrize("value", ["short1", "lettersonly", "12345678", "a" * 65 + "1"])
def test_ct04_weak_passwords_rejected(value):
    """CT-04 Password policy: 8-64 characters with letters and digits."""
    with pytest.raises(ApiError):
        security.v_password(value)


@pytest.mark.parametrize("value,expected", [("10", "10.00"), ("0.5", "0.50"), (99.99, "99.99")])
def test_ct05_money_valid(value, expected):
    """CT-05 Money parsing produces exact 2-decimal values."""
    assert security.v_money(value) == Decimal(expected)


@pytest.mark.parametrize("value", ["-5", "0", "abc", "1.234", "NaN", "Infinity", "2000000"])
def test_ct06_money_invalid(value):
    """CT-06 Money validation rejects negative, zero, non-numeric and >2 decimals."""
    with pytest.raises(ApiError):
        security.v_money(value)


# ------------------------------------------------------------ protocol / config
def test_ct07_error_codes_map_to_http_status():
    """CT-07 Protocol error codes map to the right HTTP status."""
    assert ApiError("INSUFFICIENT_FUNDS", "x").http_status == 409
    assert ApiError("AUTH_REQUIRED", "x").http_status == 401
    assert ApiError("NODE_UNAVAILABLE", "x").http_status == 503


def test_ct08_config_file_loads_all_nodes():
    """CT-08 config.ini defines the central site and two regional sites."""
    s = load_settings()
    assert set(s.nodes) == {"central", "node_a", "node_b"}
    assert s.regional_nodes == ["node_a", "node_b"]


def test_ct09_db_error_translation():
    """CT-09 Database errors are translated into protocol error codes."""
    assert tpc.translate_db_error(pymysql.err.OperationalError(1205, "")).code == "CONFLICT"
    assert tpc.translate_db_error(pymysql.err.OperationalError(2003, "")).code == "NODE_UNAVAILABLE"
    assert tpc.translate_db_error(pymysql.err.IntegrityError(1062, "")).code == "CONFLICT"


def test_ct10_report_date_range():
    """CT-10 Report date range: inclusive end date and validation."""
    start, end = reports.date_range({"from": "2026-01-01", "to": "2026-01-31"})
    assert str(start) == "2026-01-01" and str(end) == "2026-02-01"
    with pytest.raises(ApiError):
        reports.date_range({"from": "2026-02-01", "to": "2026-01-01"})
    with pytest.raises(ApiError):
        reports.date_range({"from": "01/02/2026"})


# ------------------------------------------------------------ data-access layer
def test_ct11_region_allocation_catalog(db):
    """CT-11 Region -> site allocation is read from the central catalog."""
    assert db.node_for_region("Cairo") == "node_a"
    assert db.node_for_region("Alexandria") == "node_b"
    with pytest.raises(ApiError):
        db.node_for_region("Mars")


def test_ct12_all_sites_reachable(db):
    """CT-12 Health check reaches every database site."""
    assert db.health() == {"central": "UP", "node_a": "UP", "node_b": "UP"}


# ------------------------------------------------------------ two-phase commit
def _count(db, node, sql, params=()):
    return list(db.query_one(node, sql, params).values())[0]


def test_ct13_2pc_commits_on_all_sites(db):
    """CT-13 2PC: work on two sites is committed on both and the decision is logged."""
    tx = DistributedTransaction(db, "TEST")
    tx.on("node_a", lambda c: c.execute("INSERT INTO accounts (user_id, full_name) VALUES ('u-a','A')"))
    tx.on("node_b", lambda c: c.execute("INSERT INTO accounts (user_id, full_name) VALUES ('u-b','B')"))
    tx.run()
    assert _count(db, "node_a", "SELECT COUNT(*) FROM accounts WHERE user_id='u-a'") == 1
    assert _count(db, "node_b", "SELECT COUNT(*) FROM accounts WHERE user_id='u-b'") == 1
    log = db.query_one("central", "SELECT decision, completed FROM xa_log WHERE xid=%s", (tx.gtrid,))
    assert log == {"decision": "COMMIT", "completed": 1}


def test_ct14_2pc_aborts_everywhere_if_one_site_votes_no(db):
    """CT-14 2PC: if one participant fails, the already prepared site is rolled back."""
    def fail(cur):
        raise ApiError("INSUFFICIENT_FUNDS", "no money")
    tx = DistributedTransaction(db, "TEST")
    tx.on("node_a", lambda c: c.execute("INSERT INTO accounts (user_id, full_name) VALUES ('u-a','A')"))
    tx.on("node_b", fail)
    with pytest.raises(ApiError) as exc:
        tx.run()
    assert exc.value.code == "INSUFFICIENT_FUNDS"
    assert _count(db, "node_a", "SELECT COUNT(*) FROM accounts WHERE user_id='u-a'") == 0
    assert db.query_one("central", "SELECT decision FROM xa_log WHERE xid=%s",
                        (tx.gtrid,))["decision"] == "ABORT"


def _prepare_branch(settings, gtrid, node, sql):
    cfg = settings.nodes[node]
    conn = pymysql.connect(host=cfg.host, port=cfg.port, user=cfg.user, password=cfg.password,
                           database=cfg.database, autocommit=True)
    with conn.cursor() as cur:
        cur.execute("XA START %s, %s", (gtrid, node))
        cur.execute(sql)
        cur.execute("XA END %s, %s", (gtrid, node))
        cur.execute("XA PREPARE %s, %s", (gtrid, node))
    conn.close()          # simulates a coordinator crash after phase 1


def test_ct15_recovery_commits_in_doubt_branch_with_commit_decision(db, settings):
    """CT-15 Recovery: a prepared branch whose decision was COMMIT is committed."""
    _prepare_branch(settings, "bzn-test-commit", "node_a",
                    "INSERT INTO accounts (user_id, full_name) VALUES ('rec-1','R')")
    db.query("central", "INSERT INTO xa_log (xid, operation, participants, decision) "
                        "VALUES ('bzn-test-commit','TEST','node_a,node_b','COMMIT')")
    actions = tpc.recover(db)
    assert {"xid": "bzn-test-commit", "node": "node_a", "action": "COMMIT"} in actions
    assert _count(db, "node_a", "SELECT COUNT(*) FROM accounts WHERE user_id='rec-1'") == 1


def test_ct16_recovery_presumes_abort_without_decision(db, settings):
    """CT-16 Recovery: a prepared branch with no logged decision is rolled back."""
    _prepare_branch(settings, "bzn-test-abort", "node_b",
                    "INSERT INTO accounts (user_id, full_name) VALUES ('rec-2','R')")
    actions = tpc.recover(db)
    assert {"xid": "bzn-test-abort", "node": "node_b", "action": "ROLLBACK"} in actions
    assert _count(db, "node_b", "SELECT COUNT(*) FROM accounts WHERE user_id='rec-2'") == 0


def _two_site_tx(db, before_commit, monkeypatch, lose_connection=False):
    """A two-site transaction that calls before_commit() after both sites voted YES."""
    opened = {}
    connect = db.connect

    def tracking_connect(node, autocommit=False):
        conn = connect(node, autocommit=autocommit)
        if autocommit and node != "central":
            opened.setdefault(node, conn)
        return conn

    class PausedTransaction(DistributedTransaction):
        def _decide_commit(self):
            monkeypatch.setattr(db, "connect", connect)
            if lose_connection:
                opened["node_a"].close()
                time.sleep(0.5)           # let MariaDB notice the lost connection
            before_commit()
            return super()._decide_commit()

    monkeypatch.setattr(db, "connect", tracking_connect)
    tx = PausedTransaction(db, "TEST")
    for node in ("node_a", "node_b"):
        tx.on(node, lambda c, n=node: c.execute(
            "INSERT INTO accounts (user_id, full_name) VALUES (%s, 'X')", ("race-" + n,)))
    return tx


def _saved_on(db):
    return [n for n in ("node_a", "node_b")
            if _count(db, n, "SELECT COUNT(*) FROM accounts WHERE user_id=%s", ("race-" + n,))]


def _decision(db, tx):
    row = db.query_one("central", "SELECT decision FROM xa_log WHERE xid=%s", (tx.gtrid,))
    return row and row["decision"]


@pytest.mark.parametrize("lose_connection", [False, True])
def test_ct19_recovery_skips_transactions_running_in_this_server(db, monkeypatch, lose_connection):
    """CT-19 Recovery in the same server never cancels a running transaction."""
    found = []
    tx = _two_site_tx(db, lambda: found.extend(tpc.recover(db)), monkeypatch, lose_connection)
    tx.run()
    assert found == []
    tpc.recover(db)                       # finishes node_a if its connection was lost
    assert _decision(db, tx) == "COMMIT"
    assert _saved_on(db) == ["node_a", "node_b"]
    assert db.query("central", "XA RECOVER") == []


@pytest.mark.parametrize("lose_connection", [False, True])
def test_ct20_recovery_in_another_server_aborts_every_site(db, monkeypatch, lose_connection):
    """CT-20 If another server's recovery decides first, every site rolls back."""
    def recover_like_another_server():
        with monkeypatch.context() as m:
            m.setattr(tpc, "_active", set())     # another process has its own empty set
            tpc.recover(db)

    tx = _two_site_tx(db, recover_like_another_server, monkeypatch, lose_connection)
    with pytest.raises(ApiError) as exc:
        tx.run()
    assert exc.value.code == "TRANSACTION_ABORTED"
    tpc.recover(db)
    assert _decision(db, tx) == "ABORT"
    assert _saved_on(db) == []
    assert db.query("central", "XA RECOVER") == []


def test_ct21_logged_decision_is_never_overwritten(db):
    """CT-21 The first logged decision is final."""
    for first, second in (("COMMIT", "ABORT"), ("ABORT", "COMMIT")):
        xid = "bzn-first-" + first
        assert tpc.record_decision(db, xid, "TEST", "node_a,node_b", first) == first
        assert tpc.record_decision(db, xid, "TEST", "node_a,node_b", second) == first


@pytest.mark.parametrize("saved", [True, False])
def test_ct22_lost_reply_follows_the_logged_decision(db, monkeypatch, saved):
    """CT-22 If the reply to COMMIT is lost, the log decides the result on every site."""
    original = tpc.record_decision

    def lose_first_reply(*args, **kwargs):
        monkeypatch.setattr(tpc, "record_decision", original)
        if saved:
            original(*args, **kwargs)
        raise pymysql.err.OperationalError(2013, "Lost connection")

    tx = _two_site_tx(db, lambda: monkeypatch.setattr(tpc, "record_decision", lose_first_reply),
                      monkeypatch)
    if saved:
        tx.run()
    else:
        with pytest.raises(ApiError):
            tx.run()
    assert _decision(db, tx) == ("COMMIT" if saved else "ABORT")
    assert _saved_on(db) == (["node_a", "node_b"] if saved else [])
    assert db.query("central", "XA RECOVER") == []


@pytest.mark.parametrize("saved", [True, False])
def test_ct23_unknown_decision_is_left_for_recovery(db, monkeypatch, saved):
    """CT-23 If the decision is unknown, the sites wait until recovery can read the log."""
    original = tpc.record_decision
    calls = []

    def log_unavailable(*args, **kwargs):
        calls.append(args)
        if saved and len(calls) == 1:
            original(*args, **kwargs)
        raise pymysql.err.OperationalError(2013, "Lost connection")

    tx = _two_site_tx(db, lambda: monkeypatch.setattr(tpc, "record_decision", log_unavailable),
                      monkeypatch)
    with pytest.raises(ApiError) as exc:
        tx.run()
    assert exc.value.code == "NODE_UNAVAILABLE"
    time.sleep(0.5)                       # let MariaDB notice the closed connections
    assert tpc.recover(db) == []          # the log is still unavailable: nothing is touched
    assert len(db.query("central", "XA RECOVER")) == 2

    monkeypatch.setattr(tpc, "record_decision", original)
    assert len(tpc.recover(db)) == 2
    assert _decision(db, tx) == ("COMMIT" if saved else "ABORT")
    assert _saved_on(db) == (["node_a", "node_b"] if saved else [])


# ------------------------------------------------------------ services
def test_ct17_registration_splits_user_vertically(db):
    """CT-17 Registration stores identity data centrally and money data on the home site."""
    res = accounts.register(db, {"username": "omar", "email": "o@x.com", "password": "Secret123",
                                 "full_name": "Omar", "region": "Alexandria"})
    assert res["home_node"] == "node_b"
    central = db.query_one("central", "SELECT * FROM user_directory WHERE user_id=%s", (res["user_id"],))
    assert central["password_hash"].startswith("pbkdf2:sha256")
    assert "balance" not in central
    assert db.query_one("node_b", "SELECT balance FROM accounts WHERE user_id=%s",
                        (res["user_id"],))["balance"] == 0
    assert db.query_one("node_a", "SELECT 1 FROM accounts WHERE user_id=%s", (res["user_id"],)) is None


def test_ct18_stock_adjustment_rules(db):
    """CT-18 Inventory: stock can't go negative; zero stock marks item SOLD_OUT; restock re-lists."""
    res = accounts.register(db, {"username": "mona", "email": "m@x.com", "password": "Secret123",
                                 "full_name": "Mona", "region": "Giza"})
    user = {"user_id": res["user_id"], "home_node": "node_a", "username": "mona"}
    it = items.create_item(db, user, {"title": "Lamp", "category_id": 4, "price": 50, "quantity": 2})
    with pytest.raises(ApiError):
        items.adjust_stock(db, user, it["item_id"], {"change": -3})
    assert items.adjust_stock(db, user, it["item_id"], {"change": -2})["status"] == "SOLD_OUT"
    assert items.adjust_stock(db, user, it["item_id"], {"change": 5})["status"] == "FOR_SALE"
    reasons = [r["reason"] for r in items.inventory_log(db, user)]
    assert reasons == ["RESTOCK", "ADJUST", "CREATE"]
