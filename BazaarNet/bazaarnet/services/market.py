"""Marketplace sub-system: distributed search and purchase."""
import uuid
from concurrent.futures import ThreadPoolExecutor

from ..protocol import ApiError
from ..security import v_int, v_money, v_text, v_uuid
from ..tpc import DistributedTransaction
from . import usernames
from .items import get_item

SORTS = {
    "newest": lambda r: r["created_at"],
    "price_asc": lambda r: r["price"],
    "price_desc": lambda r: r["price"],
}


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def search(db, user, args) -> dict:
    """Scatter-gather search: the same query runs in parallel on every regional
    site, then the partial results are merged, sorted and returned."""
    sql = """SELECT i.item_id, i.owner_id, i.title, i.description, i.category_id,
                    c.name AS category, i.price, i.quantity, i.created_at
               FROM items i JOIN categories c ON c.category_id = i.category_id
              WHERE i.status = 'FOR_SALE' AND i.quantity > 0 AND i.owner_id <> %s"""
    params = [user["user_id"]]
    q = (args.get("q") or "").strip()
    if q:
        q = v_text(q, "Search text", 1, 60)
        sql += " AND (i.title LIKE %s OR i.description LIKE %s)"
        params += [_like(q), _like(q)]
    if args.get("category"):
        sql += " AND i.category_id = %s"
        params.append(v_int(args["category"], "Category", 1, 10_000))
    if args.get("min_price"):
        sql += " AND i.price >= %s"
        params.append(v_money(args["min_price"], "Minimum price"))
    if args.get("max_price"):
        sql += " AND i.price <= %s"
        params.append(v_money(args["max_price"], "Maximum price"))
    sql += " ORDER BY i.created_at DESC LIMIT 200"
    sort = args.get("sort") or "newest"
    if sort not in SORTS:
        raise ApiError("VALIDATION_ERROR", "Unknown sort order")

    nodes = db.settings.regional_nodes
    results, per_node, down = [], {}, []
    with ThreadPoolExecutor(max_workers=len(nodes)) as pool:
        futures = {n: pool.submit(db.query, n, sql, params) for n in nodes}
        for node, fut in futures.items():
            try:
                rows = fut.result()
            except ApiError:
                down.append(node)         # partial results if a site is down
                continue
            per_node[node] = len(rows)
            for r in rows:
                r["node"] = node
            results.extend(rows)

    names = usernames(db, [r["owner_id"] for r in results])
    for r in results:
        info = names.get(r["owner_id"], {})
        r["seller"] = info.get("username", "?")
        r["seller_region"] = info.get("region", "?")
    results.sort(key=SORTS[sort], reverse=(sort != "price_asc"))
    return {"items": results, "count": len(results), "per_node": per_node,
            "unavailable_nodes": down}


def item_details(db, node, item_id) -> dict:
    if node not in db.settings.regional_nodes:
        raise ApiError("NOT_FOUND", "Unknown site", 404)
    item = get_item(db, node, v_uuid(item_id, "item id"))
    if item is None or item["status"] == "REMOVED":
        raise ApiError("NOT_FOUND", "Item not found", 404)
    info = usernames(db, [item["owner_id"]]).get(item["owner_id"], {})
    item["seller"] = info.get("username", "?")
    item["node"] = node
    return item


def purchase(db, user, data) -> dict:
    item_id = v_uuid(data.get("item_id"), "item id")
    seller_node = data.get("node")
    if seller_node not in db.settings.regional_nodes:
        raise ApiError("VALIDATION_ERROR", "Unknown site for this item")
    quantity = v_int(data.get("quantity", 1), "Quantity", 1, 10_000)
    expected_price = v_money(data.get("expected_price"), "Expected price")

    # Read phase (no locks) - find out who the seller is.
    item = get_item(db, seller_node, item_id)
    if item is None or item["status"] != "FOR_SALE" or item["quantity"] <= 0:
        raise ApiError("ITEM_NOT_AVAILABLE", "This item is no longer for sale")
    buyer_id, seller_id = user["user_id"], item["owner_id"]
    if seller_id == buyer_id:
        raise ApiError("CANNOT_BUY_OWN_ITEM", "You cannot buy your own item")

    buyer_node = user["home_node"]
    total = (expected_price * quantity).quantize(expected_price)
    txn_id, new_item_id = str(uuid.uuid4()), str(uuid.uuid4())
    snapshot = {}
    result = {}

    def lock_accounts(node, ids):
        # lock the account rows of this site in a fixed order (deadlock prevention)
        def work(cur):
            for uid in sorted(ids):
                cur.execute("SELECT balance FROM accounts WHERE user_id = %s FOR UPDATE", (uid,))
                if cur.fetchone() is None:
                    raise ApiError("NOT_FOUND", "Account not found", 404)
        return work

    def seller_side(cur):
        cur.execute("SELECT * FROM items WHERE item_id = %s FOR UPDATE", (item_id,))
        it = cur.fetchone()
        if it is None or it["owner_id"] != seller_id or it["status"] != "FOR_SALE":
            raise ApiError("ITEM_NOT_AVAILABLE", "This item is no longer for sale")
        if it["quantity"] < quantity:
            raise ApiError("OUT_OF_STOCK", f"Only {it['quantity']} unit(s) left in stock")
        if it["price"] != expected_price:
            raise ApiError("PRICE_CHANGED",
                           f"The price changed to {it['price']}. Please review and try again")
        snapshot.update(it)
        new_qty = it["quantity"] - quantity
        cur.execute("UPDATE items SET quantity = %s, status = %s WHERE item_id = %s",
                    (new_qty, "SOLD_OUT" if new_qty == 0 else "FOR_SALE", item_id))
        cur.execute("UPDATE accounts SET balance = balance + %s WHERE user_id = %s",
                    (total, seller_id))
        cur.execute("""INSERT INTO inventory_log (item_id, user_id, change_qty, reason, note)
                       VALUES (%s, %s, %s, 'SALE', %s)""",
                    (item_id, seller_id, -quantity, f"Sold to {user['username']}"))

    def buyer_side(cur):
        cur.execute("SELECT balance FROM accounts WHERE user_id = %s", (buyer_id,))
        balance = cur.fetchone()["balance"]
        if balance < total:
            raise ApiError("INSUFFICIENT_FUNDS",
                           f"Insufficient balance: you have {balance}, the total is {total}")
        cur.execute("UPDATE accounts SET balance = balance - %s WHERE user_id = %s",
                    (total, buyer_id))
        # the purchased units become an item owned by the buyer (not for sale)
        cur.execute("""INSERT INTO items (item_id, owner_id, title, description, category_id,
                                          price, quantity, status, source_txn_id)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, 'NOT_FOR_SALE', %s)""",
                    (new_item_id, buyer_id, item["title"], item["description"],
                     item["category_id"], expected_price, quantity, txn_id))
        cur.execute("""INSERT INTO inventory_log (item_id, user_id, change_qty, reason, note)
                       VALUES (%s, %s, %s, 'PURCHASE', 'Bought on the marketplace')""",
                    (new_item_id, buyer_id, quantity))
        result["balance"] = balance - total

    def record_transaction(cur):
        cur.execute("""INSERT INTO transactions (txn_id, buyer_id, seller_id, buyer_node,
                           seller_node, item_id, new_item_id, item_title, category_id,
                           quantity, unit_price, total)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (txn_id, buyer_id, seller_id, buyer_node, seller_node, item_id,
                     new_item_id, item["title"], item["category_id"], quantity,
                     expected_price, total))

    tx = DistributedTransaction(db, "PURCHASE")
    if buyer_node == seller_node:
        tx.on(buyer_node, lock_accounts(buyer_node, [buyer_id, seller_id]))
    else:
        tx.on(buyer_node, lock_accounts(buyer_node, [buyer_id]))
        tx.on(seller_node, lock_accounts(seller_node, [seller_id]))
    tx.on(seller_node, seller_side)
    tx.on(buyer_node, buyer_side)
    for node in {buyer_node, seller_node}:
        tx.on(node, record_transaction)
    tx.run()

    return {"txn_id": txn_id, "item_id": item_id, "new_item_id": new_item_id,
            "title": item["title"], "quantity": quantity, "unit_price": expected_price,
            "total": total, "balance": result["balance"],
            "buyer_node": buyer_node, "seller_node": seller_node,
            "distributed": buyer_node != seller_node}
