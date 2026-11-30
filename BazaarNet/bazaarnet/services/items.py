"""Item & inventory sub-system: add / edit / remove items and manage stock.

Items are stored on the regional site of their owner (derived horizontal
fragmentation), so all of these operations are local to one site.
"""
import uuid

from ..protocol import ApiError
from ..security import v_int, v_money, v_text, v_uuid
from ..tpc import DistributedTransaction

STATUSES = ("FOR_SALE", "NOT_FOR_SALE", "SOLD_OUT", "REMOVED")


def _category(db, node, value) -> int:
    cat_id = v_int(value, "Category", 1, 10_000)
    if not db.query_one(node, "SELECT 1 FROM categories WHERE category_id = %s", (cat_id,)):
        raise ApiError("VALIDATION_ERROR", "Unknown category")
    return cat_id


def _lock_own_item(cur, user, item_id):
    cur.execute("SELECT * FROM items WHERE item_id = %s FOR UPDATE", (item_id,))
    item = cur.fetchone()
    if item is None or item["owner_id"] != user["user_id"]:
        raise ApiError("NOT_FOUND", "Item not found in your inventory", 404)
    if item["status"] == "REMOVED":
        raise ApiError("ITEM_NOT_AVAILABLE", "This item has been removed")
    return item


def _log(cur, item_id, user_id, change, reason, note=""):
    cur.execute("""INSERT INTO inventory_log (item_id, user_id, change_qty, reason, note)
                   VALUES (%s, %s, %s, %s, %s)""", (item_id, user_id, change, reason, note))


def get_item(db, node, item_id):
    return db.query_one(node, """SELECT i.*, c.name AS category FROM items i
                                   JOIN categories c ON c.category_id = i.category_id
                                  WHERE i.item_id = %s""", (item_id,))


def create_item(db, user, data) -> dict:
    node = user["home_node"]
    title = v_text(data.get("title"), "Title", 3, 100)
    description = v_text(data.get("description", ""), "Description", 0, 1000)
    category_id = _category(db, node, data.get("category_id"))
    price = v_money(data.get("price"), "Price")
    quantity = v_int(data.get("quantity", 1), "Quantity", 1, 10_000)
    item_id = str(uuid.uuid4())

    def work(cur):
        cur.execute("""INSERT INTO items (item_id, owner_id, title, description, category_id,
                                          price, quantity, status)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, 'FOR_SALE')""",
                    (item_id, user["user_id"], title, description, category_id, price, quantity))
        _log(cur, item_id, user["user_id"], quantity, "CREATE", "Item listed for sale")

    DistributedTransaction(db, "ADD_ITEM").on(node, work).run()
    return get_item(db, node, item_id)


def list_my_items(db, user, status=None) -> list:
    sql = """SELECT i.*, c.name AS category FROM items i
               JOIN categories c ON c.category_id = i.category_id
              WHERE i.owner_id = %s"""
    params = [user["user_id"]]
    if status:
        if status not in STATUSES:
            raise ApiError("VALIDATION_ERROR", "Unknown status filter")
        sql += " AND i.status = %s"
        params.append(status)
    else:
        sql += " AND i.status <> 'REMOVED'"
    sql += " ORDER BY i.updated_at DESC"
    return db.query(user["home_node"], sql, params)


def update_item(db, user, item_id, data) -> dict:
    item_id = v_uuid(item_id, "item id")
    node = user["home_node"]
    fields, params = [], []
    if "title" in data:
        fields.append("title = %s")
        params.append(v_text(data["title"], "Title", 3, 100))
    if "description" in data:
        fields.append("description = %s")
        params.append(v_text(data["description"], "Description", 0, 1000))
    if "category_id" in data:
        fields.append("category_id = %s")
        params.append(_category(db, node, data["category_id"]))
    if "price" in data:
        fields.append("price = %s")
        params.append(v_money(data["price"], "Price"))
    if not fields:
        raise ApiError("VALIDATION_ERROR", "Nothing to update")

    def work(cur):
        _lock_own_item(cur, user, item_id)
        cur.execute(f"UPDATE items SET {', '.join(fields)} WHERE item_id = %s",
                    params + [item_id])

    DistributedTransaction(db, "EDIT_ITEM").on(node, work).run()
    return get_item(db, node, item_id)


def remove_item(db, user, item_id) -> dict:
    item_id = v_uuid(item_id, "item id")

    def work(cur):
        item = _lock_own_item(cur, user, item_id)
        cur.execute("UPDATE items SET status = 'REMOVED', quantity = 0 WHERE item_id = %s",
                    (item_id,))
        _log(cur, item_id, user["user_id"], -item["quantity"], "REMOVE", "Item removed")

    DistributedTransaction(db, "REMOVE_ITEM").on(user["home_node"], work).run()
    return {"item_id": item_id, "status": "REMOVED"}


def adjust_stock(db, user, item_id, data) -> dict:
    item_id = v_uuid(item_id, "item id")
    change = v_int(data.get("change"), "Stock change", -10_000, 10_000)
    if change == 0:
        raise ApiError("VALIDATION_ERROR", "Stock change cannot be zero")
    note = v_text(data.get("note", ""), "Note", 0, 200)

    def work(cur):
        item = _lock_own_item(cur, user, item_id)
        new_qty = item["quantity"] + change
        if new_qty < 0:
            raise ApiError("VALIDATION_ERROR",
                           f"Stock cannot go below zero (current stock {item['quantity']})")
        status = item["status"]
        if status == "SOLD_OUT" and new_qty > 0:
            status = "FOR_SALE"
        elif status == "FOR_SALE" and new_qty == 0:
            status = "SOLD_OUT"
        cur.execute("UPDATE items SET quantity = %s, status = %s WHERE item_id = %s",
                    (new_qty, status, item_id))
        _log(cur, item_id, user["user_id"], change,
             "RESTOCK" if change > 0 else "ADJUST", note)

    DistributedTransaction(db, "ADJUST_STOCK").on(user["home_node"], work).run()
    return get_item(db, user["home_node"], item_id)


def set_status(db, user, item_id, data) -> dict:
    """List an owned item for sale (e.g. re-sell a purchased item) or take it off sale."""
    item_id = v_uuid(item_id, "item id")
    target = data.get("status")
    if target not in ("FOR_SALE", "NOT_FOR_SALE"):
        raise ApiError("VALIDATION_ERROR", "Status must be FOR_SALE or NOT_FOR_SALE")
    price = v_money(data["price"], "Price") if data.get("price") not in (None, "") else None

    def work(cur):
        item = _lock_own_item(cur, user, item_id)
        if target == "FOR_SALE" and item["quantity"] <= 0:
            raise ApiError("OUT_OF_STOCK", "Add stock before listing this item for sale")
        cur.execute("UPDATE items SET status = %s, price = COALESCE(%s, price) WHERE item_id = %s",
                    (target, price, item_id))
        _log(cur, item_id, user["user_id"], 0,
             "RELIST" if target == "FOR_SALE" else "UNLIST",
             "Listed for sale" if target == "FOR_SALE" else "Taken off sale")

    DistributedTransaction(db, "SET_ITEM_STATUS").on(user["home_node"], work).run()
    return get_item(db, user["home_node"], item_id)


def inventory_log(db, user, limit=200) -> list:
    return db.query(user["home_node"],
                    """SELECT l.log_id, l.item_id, i.title, l.change_qty, l.reason, l.note,
                              l.created_at
                         FROM inventory_log l LEFT JOIN items i ON i.item_id = l.item_id
                        WHERE l.user_id = %s ORDER BY l.log_id DESC LIMIT %s""",
                    (user["user_id"], limit))


def inventory_summary(db, user) -> dict:
    rows = db.query(user["home_node"],
                    """SELECT status, COUNT(*) AS items, COALESCE(SUM(quantity),0) AS units,
                              COALESCE(SUM(quantity * price),0) AS value
                         FROM items WHERE owner_id = %s GROUP BY status""",
                    (user["user_id"],))
    return {r["status"]: r for r in rows}
