"""Report sub-system.

System-wide reports are computed with *distributed aggregation*: every
regional site computes a partial aggregate in parallel, and the application
server merges the partial results. A purchase between two sites is stored on
both of them, so site-level aggregates only count rows where
seller_node = <that site>; this way each purchase is counted exactly once.
"""
import datetime
from collections import defaultdict
from decimal import Decimal

from ..protocol import ApiError
from . import usernames


def date_range(args):
    def parse(value, default):
        if not value:
            return default
        try:
            return datetime.date.fromisoformat(value)
        except ValueError:
            raise ApiError("VALIDATION_ERROR", "Dates must use the format YYYY-MM-DD")
    start = parse(args.get("from"), datetime.date(2000, 1, 1))
    end = parse(args.get("to"), datetime.date.today())
    if end < start:
        raise ApiError("VALIDATION_ERROR", "'to' date must be after 'from' date")
    return start, end + datetime.timedelta(days=1)      # end is inclusive


def _per_node(db, sql_fn):
    """Run a per-site query in parallel; sql_fn(node) -> (sql, params)."""
    from concurrent.futures import ThreadPoolExecutor
    nodes = db.settings.regional_nodes
    with ThreadPoolExecutor(max_workers=len(nodes)) as pool:
        futures = {n: pool.submit(db.query, n, *sql_fn(n)) for n in nodes}
        return {n: f.result() for n, f in futures.items()}


# --------------------------------------------------------------- user reports
def my_transactions(db, user, args) -> dict:
    start, end = date_range(args)
    rows = db.query(user["home_node"],
                    """SELECT t.*, c.name AS category,
                              IF(t.buyer_id = %s, 'PURCHASE', 'SALE') AS type
                         FROM transactions t JOIN categories c ON c.category_id = t.category_id
                        WHERE (t.buyer_id = %s OR t.seller_id = %s)
                          AND t.created_at >= %s AND t.created_at < %s
                        ORDER BY t.created_at DESC""",
                    (user["user_id"],) * 3 + (start, end))
    names = usernames(db, [r["buyer_id"] for r in rows] + [r["seller_id"] for r in rows])
    spent = earned = Decimal("0")
    out = []
    for r in rows:
        other = r["seller_id"] if r["type"] == "PURCHASE" else r["buyer_id"]
        if r["type"] == "PURCHASE":
            spent += r["total"]
        else:
            earned += r["total"]
        out.append({"date": r["created_at"], "type": r["type"], "txn_id": r["txn_id"],
                    "item": r["item_title"], "category": r["category"],
                    "quantity": r["quantity"], "unit_price": r["unit_price"],
                    "total": r["total"],
                    "counterparty": names.get(other, {}).get("username", "?")})
    deposits = db.query_one(user["home_node"],
                            """SELECT COUNT(*) AS n, COALESCE(SUM(amount),0) AS total
                                 FROM deposits WHERE user_id = %s
                                  AND created_at >= %s AND created_at < %s""",
                            (user["user_id"], start, end))
    return {"rows": out, "summary": {"purchases": sum(r["type"] == "PURCHASE" for r in out),
                                     "sales": sum(r["type"] == "SALE" for r in out),
                                     "total_spent": spent, "total_earned": earned,
                                     "net": earned - spent,
                                     "deposits_count": deposits["n"],
                                     "deposits_total": deposits["total"]}}


# --------------------------------------------------------------- admin reports
def all_transactions(db, args) -> dict:
    start, end = date_range(args)
    parts = _per_node(db, lambda n: (
        """SELECT t.*, c.name AS category FROM transactions t
             JOIN categories c ON c.category_id = t.category_id
            WHERE t.seller_node = %s AND t.created_at >= %s AND t.created_at < %s""",
        (n, start, end)))
    rows = [r for part in parts.values() for r in part]
    names = usernames(db, [r["buyer_id"] for r in rows] + [r["seller_id"] for r in rows])
    out = [{"date": r["created_at"], "txn_id": r["txn_id"], "item": r["item_title"],
            "category": r["category"], "quantity": r["quantity"],
            "unit_price": r["unit_price"], "total": r["total"],
            "buyer": names.get(r["buyer_id"], {}).get("username", "?"),
            "seller": names.get(r["seller_id"], {}).get("username", "?"),
            "buyer_node": r["buyer_node"], "seller_node": r["seller_node"],
            "type": "CROSS-SITE" if r["buyer_node"] != r["seller_node"] else "LOCAL"}
           for r in rows]
    out.sort(key=lambda r: r["date"], reverse=True)
    return {"rows": out, "summary": {"count": len(out),
                                     "volume": sum((r["total"] for r in out), Decimal("0")),
                                     "cross_site": sum(r["type"] == "CROSS-SITE" for r in out)}}


def sales_by_category(db, args) -> dict:
    start, end = date_range(args)
    parts = _per_node(db, lambda n: (
        """SELECT c.name AS category, COUNT(*) AS sales, SUM(t.quantity) AS units,
                  SUM(t.total) AS revenue
             FROM transactions t JOIN categories c ON c.category_id = t.category_id
            WHERE t.seller_node = %s AND t.created_at >= %s AND t.created_at < %s
            GROUP BY c.name""", (n, start, end)))
    merged = defaultdict(lambda: {"sales": 0, "units": 0, "revenue": Decimal("0")})
    for part in parts.values():                        # merge partial aggregates
        for r in part:
            m = merged[r["category"]]
            m["sales"] += r["sales"]
            m["units"] += int(r["units"])
            m["revenue"] += r["revenue"]
    rows = [{"category": k, **v} for k, v in merged.items()]
    rows.sort(key=lambda r: r["revenue"], reverse=True)
    return {"rows": rows}


def top_sellers(db, args) -> dict:
    start, end = date_range(args)
    parts = _per_node(db, lambda n: (
        """SELECT seller_id, COUNT(*) AS sales, SUM(quantity) AS units, SUM(total) AS revenue
             FROM transactions
            WHERE seller_node = %s AND created_at >= %s AND created_at < %s
            GROUP BY seller_id""", (n, start, end)))
    rows = [dict(r, node=n) for n, part in parts.items() for r in part]
    names = usernames(db, [r["seller_id"] for r in rows])
    out = [{"seller": names.get(r["seller_id"], {}).get("username", "?"),
            "region": names.get(r["seller_id"], {}).get("region", "?"), "node": r["node"],
            "sales": r["sales"], "units": int(r["units"]), "revenue": r["revenue"]}
           for r in rows]
    out.sort(key=lambda r: r["revenue"], reverse=True)
    return {"rows": out[:20]}


def daily_volume(db, args) -> dict:
    start, end = date_range(args)
    parts = _per_node(db, lambda n: (
        """SELECT DATE(created_at) AS day, COUNT(*) AS txns, SUM(total) AS volume
             FROM transactions
            WHERE seller_node = %s AND created_at >= %s AND created_at < %s
            GROUP BY DATE(created_at)""", (n, start, end)))
    merged = defaultdict(lambda: {"txns": 0, "volume": Decimal("0")})
    for part in parts.values():
        for r in part:
            merged[r["day"]]["txns"] += r["txns"]
            merged[r["day"]]["volume"] += r["volume"]
    rows = [{"day": d, **v} for d, v in sorted(merged.items())]
    return {"rows": rows}


def deposits_report(db, args) -> dict:
    start, end = date_range(args)
    parts = _per_node(db, lambda n: (
        """SELECT DATE(created_at) AS day, COUNT(*) AS deposits, SUM(amount) AS total
             FROM deposits WHERE created_at >= %s AND created_at < %s
            GROUP BY DATE(created_at)""", (start, end)))
    rows = [dict(r, node=n) for n, part in parts.items() for r in part]
    rows.sort(key=lambda r: (r["day"], r["node"]))
    return {"rows": rows}


def node_statistics(db) -> dict:
    """How the data is distributed over the sites (fragment sizes)."""
    parts = _per_node(db, lambda n: ("""
        SELECT (SELECT COUNT(*) FROM accounts) AS accounts,
               (SELECT COALESCE(SUM(balance),0) FROM accounts) AS total_balance,
               (SELECT COUNT(*) FROM items WHERE status <> 'REMOVED') AS items,
               (SELECT COUNT(*) FROM items WHERE status = 'FOR_SALE' AND quantity > 0) AS for_sale,
               (SELECT COUNT(*) FROM transactions) AS txn_rows_stored,
               (SELECT COUNT(*) FROM transactions WHERE buyer_node <> seller_node) AS cross_site_rows,
               (SELECT COUNT(*) FROM deposits) AS deposits""", ()))
    regions = defaultdict(list)
    for region, node in db.region_map().items():
        regions[node].append(region)
    rows = [{"node": n, "database": db.settings.nodes[n].database,
             "server": f"{db.settings.nodes[n].host}:{db.settings.nodes[n].port}",
             "regions": ", ".join(sorted(regions[n])), **part[0]}
            for n, part in parts.items()]
    central = db.query_one("central", """
        SELECT (SELECT COUNT(*) FROM user_directory) AS users,
               (SELECT COUNT(*) FROM sessions WHERE expires_at > NOW()) AS active_sessions,
               (SELECT COUNT(*) FROM xa_log WHERE decision = 'COMMIT') AS commits_2pc,
               (SELECT COUNT(*) FROM xa_log WHERE decision = 'ABORT') AS aborts_2pc""")
    return {"rows": rows, "central": central, "health": db.health()}
