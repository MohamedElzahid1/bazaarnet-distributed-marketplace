"""System tests: the whole system (protocol + server + three database sites) end to end."""
import threading

from bazaarnet.app import create_app

from .conftest import ApiClient, make_settings


# ------------------------------------------------------------ accounts
def test_st01_register_and_login(client_factory):
    """ST-01 A new user can register, log in and see an empty account."""
    c = client_factory()
    status, body = c.register("ahmed", "Cairo")
    assert status == 201 and body["code"] == "CREATED" and body["protocol"] == "BZN/1.0"
    status, body = c.login("ahmed")
    assert status == 200 and body["data"]["user"]["home_node"] == "node_a"
    acc = c.call("GET", "/account")[1]["data"]
    assert acc["balance"] == 0 and acc["items_for_sale"] == 0


def test_st02_duplicate_username_and_email(client_factory):
    """ST-02 Usernames and e-mails must be unique across all sites."""
    c = client_factory()
    c.register("ahmed", "Cairo")
    c.call("POST", "/auth/register", {"username": "ahmed", "email": "new@test.com",
                                      "password": "Secret123", "full_name": "Xy", "region": "Delta"},
           expect="USERNAME_TAKEN")
    c.call("POST", "/auth/register", {"username": "other", "email": "ahmed@test.com",
                                      "password": "Secret123", "full_name": "Xy", "region": "Delta"},
           expect="EMAIL_TAKEN")


def test_st03_wrong_password_and_lockout(client_factory):
    """ST-03 Wrong passwords are rejected; 5 failures lock the account."""
    c = client_factory()
    c.register("sara", "Delta")
    for _ in range(5):
        assert c.login("sara", "Wrong1234")[1]["code"] == "INVALID_CREDENTIALS"
    assert c.login("sara")[1]["code"] == "ACCOUNT_LOCKED"


def test_st04_protected_endpoints_need_a_session(client_factory):
    """ST-04 Requests without a valid token are refused; logout ends the session."""
    c = client_factory()
    c.call("GET", "/account", expect="AUTH_REQUIRED")
    c.token = "forged-token"
    c.call("GET", "/account", expect="AUTH_REQUIRED")
    c.token = None
    c.signup("omar", "Alexandria")
    c.call("POST", "/auth/logout", expect="OK")
    c.call("GET", "/account", expect="AUTH_REQUIRED")


def test_st05_deposit_cash(client_factory):
    """ST-05 Deposits increase the balance; invalid amounts are rejected."""
    c = client_factory().signup("ahmed", cash=0)
    c.call("POST", "/account/deposit", {"amount": "1500.50"}, expect="OK")
    c.call("POST", "/account/deposit", {"amount": -10}, expect="VALIDATION_ERROR")
    c.call("POST", "/account/deposit", {"amount": "500000"}, expect="VALIDATION_ERROR")
    assert c.balance() == 1500.5
    assert len(c.call("GET", "/account/deposits")[1]["data"]["deposits"]) == 1


# ------------------------------------------------------------ items / inventory
def test_st06_add_edit_remove_item(client_factory):
    """ST-06 Add, edit and remove an item."""
    c = client_factory().signup("mona", "Giza")
    it = c.add_item("Old phone", 300, 2)
    _, body = c.call("PUT", f"/items/{it['item_id']}", {"title": "Used phone", "price": 250},
                     expect="OK")
    assert body["data"]["title"] == "Used phone" and body["data"]["price"] == 250
    c.call("DELETE", f"/items/{it['item_id']}", expect="OK")
    assert c.call("GET", "/items")[1]["data"]["items"] == []
    assert len(c.call("GET", "/items?status=REMOVED")[1]["data"]["items"]) == 1


def test_st07_cannot_modify_other_users_items(client_factory):
    """ST-07 A user cannot edit or remove somebody else's item."""
    owner = client_factory().signup("mona", "Giza")
    it = owner.add_item("Bag", 100)
    other = client_factory().signup("ahmed", "Cairo")
    other.call("PUT", f"/items/{it['item_id']}", {"price": 1}, expect="NOT_FOUND")
    other.call("DELETE", f"/items/{it['item_id']}", expect="NOT_FOUND")


def test_st08_inventory_management(client_factory):
    """ST-08 Restock, unlist and relist an item; movements are logged."""
    c = client_factory().signup("sara", "Delta")
    it = c.add_item("LEGO", 900, 1)
    assert c.call("POST", f"/items/{it['item_id']}/stock", {"change": 4},
                  expect="OK")[1]["data"]["quantity"] == 5
    c.call("POST", f"/items/{it['item_id']}/status", {"status": "NOT_FOR_SALE"}, expect="OK")
    c.call("POST", f"/items/{it['item_id']}/status", {"status": "FOR_SALE", "price": 950},
           expect="OK")
    log = c.call("GET", "/inventory/log")[1]["data"]["log"]
    assert [r["reason"] for r in log] == ["RELIST", "UNLIST", "RESTOCK", "CREATE"]


# ------------------------------------------------------------ search
def test_st09_search_merges_results_from_all_sites(client_factory):
    """ST-09 Search gathers items from both regional sites and hides the user's own items."""
    a = client_factory().signup("ahmed", "Cairo")
    a.add_item("Gaming laptop", 20000)
    b = client_factory().signup("omar", "Alexandria")
    b.add_item("Office laptop", 9000)
    b.add_item("Football", 300, category_id=5)
    viewer = client_factory().signup("sara", "Delta")
    data = viewer.call("GET", "/market/search?q=laptop&sort=price_asc")[1]["data"]
    assert [i["title"] for i in data["items"]] == ["Office laptop", "Gaming laptop"]
    assert data["per_node"] == {"node_a": 1, "node_b": 1}
    own = b.call("GET", "/market/search")[1]["data"]
    assert [i["title"] for i in own["items"]] == ["Gaming laptop"]
    filt = viewer.call("GET", "/market/search?category=5&max_price=500")[1]["data"]
    assert [i["title"] for i in filt["items"]] == ["Football"]


def test_st10_search_is_safe_against_sql_injection(client_factory):
    """ST-10 SQL injection text in search is treated as plain text."""
    a = client_factory().signup("ahmed", "Cairo")
    a.add_item("Chair", 100)
    v = client_factory().signup("mona", "Giza")
    status, body = v.call("GET", "/market/search?q=%27%20OR%201%3D1%20--%20")
    assert status == 200 and body["data"]["count"] == 0


# ------------------------------------------------------------ purchase
def _buy(c, item, qty=1, price=None):
    return c.call("POST", "/market/purchase", {
        "item_id": item["item_id"], "node": item.get("node") or item["_node"], "quantity": qty,
        "expected_price": price if price is not None else item["price"]})


def test_st11_purchase_on_same_site(client_factory):
    """ST-11 Purchase between two users of the same site (local transaction)."""
    seller = client_factory().signup("ahmed", "Cairo")
    it = dict(seller.add_item("Book", 200, 3), _node="node_a")
    buyer = client_factory().signup("mona", "Giza", cash=1000)
    _, body = _buy(buyer, it, 2)
    assert body["code"] == "OK" and body["data"]["distributed"] is False
    assert buyer.balance() == 600 and seller.balance() == 400
    mine = buyer.call("GET", "/items?status=NOT_FOR_SALE")[1]["data"]["items"]
    assert mine[0]["title"] == "Book" and mine[0]["quantity"] == 2
    assert seller.call("GET", "/items")[1]["data"]["items"][0]["quantity"] == 1


def test_st12_purchase_across_sites_uses_2pc(client_factory, db):
    """ST-12 Cross-site purchase: money and item move atomically between two sites."""
    seller = client_factory().signup("omar", "Alexandria")
    it = dict(seller.add_item("Phone", 5000, 1), _node="node_b")
    buyer = client_factory().signup("ahmed", "Cairo", cash=8000)
    _, body = _buy(buyer, it)
    assert body["code"] == "OK" and body["data"]["distributed"] is True
    assert buyer.balance() == 3000 and seller.balance() == 5000
    assert seller.call("GET", "/items?status=SOLD_OUT")[1]["data"]["items"][0]["quantity"] == 0
    # the transaction is stored on both sites (derived fragmentation)
    for node in ("node_a", "node_b"):
        assert db.query_one(node, "SELECT COUNT(*) n FROM transactions")["n"] == 1
    assert db.query_one("central", "SELECT decision FROM xa_log WHERE operation='PURCHASE'")[
        "decision"] == "COMMIT"
    assert len(buyer.call("GET", "/account/purchases")[1]["data"]["purchases"]) == 1
    assert len(seller.call("GET", "/account/sales")[1]["data"]["sales"]) == 1


def test_st13_insufficient_funds_changes_nothing(client_factory, db):
    """ST-13 Failed cross-site purchase (not enough money) leaves both sites unchanged."""
    seller = client_factory().signup("omar", "Alexandria")
    it = dict(seller.add_item("Bike", 9000, 1), _node="node_b")
    buyer = client_factory().signup("ahmed", "Cairo", cash=1000)
    _, body = _buy(buyer, it)
    assert body["code"] == "INSUFFICIENT_FUNDS"
    assert buyer.balance() == 1000 and seller.balance() == 0
    assert seller.call("GET", "/items")[1]["data"]["items"][0]["quantity"] == 1
    for node in ("node_a", "node_b"):
        assert db.query_one(node, "SELECT COUNT(*) n FROM transactions")["n"] == 0


def test_st14_purchase_rule_checks(client_factory):
    """ST-14 Purchase rules: own item, changed price, too many units, unavailable item."""
    seller = client_factory().signup("omar", "Alexandria")
    it = dict(seller.add_item("Ball", 100, 2), _node="node_b")
    seller.call("POST", "/market/purchase", {"item_id": it["item_id"], "node": "node_b",
                                             "quantity": 1, "expected_price": 100},
                expect="CANNOT_BUY_OWN_ITEM")
    buyer = client_factory().signup("ahmed", "Cairo", cash=5000)
    assert _buy(buyer, it, 1, price=90)[1]["code"] == "PRICE_CHANGED"
    assert _buy(buyer, it, 3)[1]["code"] == "OUT_OF_STOCK"
    seller.call("POST", f"/items/{it['item_id']}/status", {"status": "NOT_FOR_SALE"}, expect="OK")
    assert _buy(buyer, it, 1)[1]["code"] == "ITEM_NOT_AVAILABLE"
    assert buyer.balance() == 5000


def test_st15_concurrent_buyers_last_unit(app, client_factory, db):
    """ST-15 Concurrency: 6 buyers on both sites race for the last unit - exactly one wins."""
    seller = client_factory().signup("omar", "Alexandria")
    it = dict(seller.add_item("Rare watch", 1000, 1), _node="node_b")
    regions = ["Cairo", "Alexandria", "Giza", "Delta", "Cairo", "Canal"]
    buyers = [client_factory().signup(f"buyer{i}", regions[i], cash=2000) for i in range(6)]
    results = []

    def attempt(c):
        results.append(_buy(c, it)[1]["code"])

    threads = [threading.Thread(target=attempt, args=(b,)) for b in buyers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("OK") == 1, results
    assert all(r in ("OK", "OUT_OF_STOCK", "ITEM_NOT_AVAILABLE", "CONFLICT") for r in results)
    assert sorted(b.balance() for b in buyers) == [1000] + [2000] * 5
    assert seller.balance() == 1000


def test_st16_buyer_can_resell_purchased_item(client_factory):
    """ST-16 The purchased item belongs to the buyer, who can sell it again."""
    a = client_factory().signup("ahmed", "Cairo")
    it = dict(a.add_item("Guitar", 1000, 1), _node="node_a")
    b = client_factory().signup("omar", "Alexandria", cash=1500)
    _buy(b, it)
    owned = b.call("GET", "/items?status=NOT_FOR_SALE")[1]["data"]["items"][0]
    b.call("POST", f"/items/{owned['item_id']}/status", {"status": "FOR_SALE", "price": 1200},
           expect="OK")
    c = client_factory().signup("sara", "Delta", cash=2000)
    found = c.call("GET", "/market/search?q=Guitar")[1]["data"]["items"]
    assert len(found) == 1 and found[0]["seller"] == "omar" and found[0]["price"] == 1200
    assert _buy(c, found[0])[1]["code"] == "OK"
    assert b.balance() == 1700


# ------------------------------------------------------------ reports
def test_st17_reports_count_each_transaction_once(client_factory):
    """ST-17 Reports: user report totals and system reports without double counting."""
    s1 = client_factory().signup("ahmed", "Cairo")
    s2 = client_factory().signup("omar", "Alexandria")
    i1 = dict(s1.add_item("Book", 100, 5, category_id=2), _node="node_a")
    i2 = dict(s2.add_item("Ball", 50, 5, category_id=5), _node="node_b")
    buyer = client_factory().signup("mona", "Giza", cash=1000)
    _buy(buyer, i1, 2)        # local
    _buy(buyer, i2, 1)        # cross-site
    mine = buyer.call("GET", "/reports/my-transactions")[1]["data"]["summary"]
    assert mine["purchases"] == 2 and mine["total_spent"] == 250
    admin = client_factory().signup("boss", "Cairo")
    admin.call("GET", "/admin/reports/transactions", expect="FORBIDDEN")
    from bazaarnet.db import Database
    Database(make_settings()).query("central",
                                    "UPDATE user_directory SET role='ADMIN' WHERE username='boss'")
    data = admin.call("GET", "/admin/reports/transactions")[1]["data"]
    assert data["summary"] == {"count": 2, "volume": 250, "cross_site": 1}
    cats = admin.call("GET", "/admin/reports/sales-by-category")[1]["data"]["rows"]
    assert {r["category"]: r["revenue"] for r in cats} == {"Books": 200, "Sports": 50}
    nodes = admin.call("GET", "/admin/reports/node-stats")[1]["data"]
    assert {r["node"]: r["txn_rows_stored"] for r in nodes["rows"]} == {"node_a": 2, "node_b": 1}


def test_st18_csv_export(client_factory):
    """ST-18 Reports can be exported as CSV files."""
    c = client_factory().signup("ahmed", "Cairo", cash=100)
    resp = c.http.get("/api/v1/reports/my-transactions?format=csv",
                      headers={"Authorization": f"Bearer {c.token}"})
    assert resp.status_code == 200 and resp.mimetype == "text/csv"


# ------------------------------------------------------------ fault tolerance & security
def test_st19_site_failure_is_handled(client_factory):
    """ST-19 If a regional site is down, search returns partial results and
    purchases needing that site fail cleanly."""
    seller = client_factory().signup("omar", "Alexandria")
    it = dict(seller.add_item("Desk", 700, 1), _node="node_b")
    client_factory().signup("ahmed", "Cairo", cash=1000).add_item("Lamp", 80)
    broken = create_app(make_settings({"node_b": 3999}))   # node_b unreachable
    c = ApiClient(broken)
    c.signup("mona", "Giza", cash=1000)
    data = c.call("GET", "/market/search")[1]["data"]
    assert data["unavailable_nodes"] == ["node_b"] and [i["title"] for i in data["items"]] == ["Lamp"]
    status, body = _buy(c, it)
    assert status == 503 and body["code"] == "NODE_UNAVAILABLE"
    assert c.balance() == 1000


def test_st20_security_headers_and_html_is_not_executed(client_factory):
    """ST-20 Security headers are sent; HTML in item titles is stored as plain text."""
    c = client_factory().signup("ahmed", "Cairo")
    it = c.add_item("<script>alert(1)</script>", 10)
    assert it["title"] == "<script>alert(1)</script>"      # stored as data, shown with textContent
    resp = c.http.get("/")
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
    assert c.http.get("/api/v1/health").headers["X-Protocol-Version"] == "BZN/1.0"
