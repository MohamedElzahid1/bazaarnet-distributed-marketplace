"""HTTP end-points of the BZN/1.0 application protocol (all under /api/v1)."""
import csv
import io

from flask import Blueprint, Response, current_app, g, request

from . import tpc
from .protocol import ApiError, ok
from .security import body, require_auth
from .services import accounts, items, market, reports

api = Blueprint("api", __name__, url_prefix="/api/v1")


def db():
    return current_app.extensions["bazaar_db"]


def report_response(result: dict, name: str):
    """Reports can be returned as JSON (default) or as CSV with ?format=csv."""
    if request.args.get("format") != "csv":
        return ok(result)
    rows = result.get("rows", [])
    buf = io.StringIO()
    if rows:
        writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={name}.csv"})


# ------------------------------------------------------------------ public
@api.get("/health")
def health():
    return ok({"nodes": db().health()})


@api.get("/regions")
def regions():
    return ok({"regions": sorted(db().region_map())})


@api.get("/categories")
def categories():
    return ok({"categories": db().query("central",
                                        "SELECT category_id, name FROM categories ORDER BY category_id")})


@api.post("/auth/register")
def register():
    return ok(accounts.register(db(), body()), "Account created", "CREATED", 201)


@api.post("/auth/login")
def login():
    data = accounts.login(db(), body(), current_app.config["SESSION_MINUTES"])
    return ok(data, "Logged in")


@api.post("/auth/logout")
@require_auth()
def logout():
    accounts.logout(db(), g.token_hash)
    return ok(message="Logged out")


# ------------------------------------------------------------------ account
@api.get("/account")
@require_auth()
def account():
    return ok(accounts.profile(db(), g.user))


@api.post("/account/deposit")
@require_auth()
def deposit():
    return ok(accounts.deposit(db(), g.user, body()), "Deposit completed")


@api.get("/account/deposits")
@require_auth()
def deposits():
    return ok({"deposits": accounts.list_deposits(db(), g.user)})


@api.get("/account/purchases")
@require_auth()
def purchases():
    return ok({"purchases": accounts.purchases(db(), g.user)})


@api.get("/account/sales")
@require_auth()
def sales():
    return ok({"sales": accounts.sales(db(), g.user)})


# ------------------------------------------------------------------ items / inventory
@api.get("/items")
@require_auth()
def my_items():
    return ok({"items": items.list_my_items(db(), g.user, request.args.get("status"))})


@api.post("/items")
@require_auth()
def add_item():
    return ok(items.create_item(db(), g.user, body()), "Item added", "CREATED", 201)


@api.put("/items/<item_id>")
@require_auth()
def edit_item(item_id):
    return ok(items.update_item(db(), g.user, item_id, body()), "Item updated")


@api.delete("/items/<item_id>")
@require_auth()
def delete_item(item_id):
    return ok(items.remove_item(db(), g.user, item_id), "Item removed")


@api.post("/items/<item_id>/stock")
@require_auth()
def stock(item_id):
    return ok(items.adjust_stock(db(), g.user, item_id, body()), "Stock updated")


@api.post("/items/<item_id>/status")
@require_auth()
def item_status(item_id):
    return ok(items.set_status(db(), g.user, item_id, body()), "Item status updated")


@api.get("/inventory/log")
@require_auth()
def inventory_log():
    return ok({"log": items.inventory_log(db(), g.user)})


@api.get("/inventory/summary")
@require_auth()
def inventory_summary():
    return ok({"summary": items.inventory_summary(db(), g.user)})


# ------------------------------------------------------------------ marketplace
@api.get("/market/search")
@require_auth()
def search():
    return ok(market.search(db(), g.user, request.args))


@api.get("/market/items/<node>/<item_id>")
@require_auth()
def item_details(node, item_id):
    return ok(market.item_details(db(), node, item_id))


@api.post("/market/purchase")
@require_auth()
def purchase():
    return ok(market.purchase(db(), g.user, body()), "Purchase completed")


# ------------------------------------------------------------------ reports
@api.get("/reports/my-transactions")
@require_auth()
def my_transactions():
    return report_response(reports.my_transactions(db(), g.user, request.args), "my_transactions")


@api.get("/admin/reports/transactions")
@require_auth(admin=True)
def admin_transactions():
    return report_response(reports.all_transactions(db(), request.args), "transactions")


@api.get("/admin/reports/sales-by-category")
@require_auth(admin=True)
def admin_categories():
    return report_response(reports.sales_by_category(db(), request.args), "sales_by_category")


@api.get("/admin/reports/top-sellers")
@require_auth(admin=True)
def admin_top_sellers():
    return report_response(reports.top_sellers(db(), request.args), "top_sellers")


@api.get("/admin/reports/daily-volume")
@require_auth(admin=True)
def admin_daily():
    return report_response(reports.daily_volume(db(), request.args), "daily_volume")


@api.get("/admin/reports/deposits")
@require_auth(admin=True)
def admin_deposits():
    return report_response(reports.deposits_report(db(), request.args), "deposits")


@api.get("/admin/reports/node-stats")
@require_auth(admin=True)
def admin_nodes():
    return report_response(reports.node_statistics(db()), "node_statistics")


@api.post("/admin/recover")
@require_auth(admin=True)
def admin_recover():
    return ok({"actions": tpc.recover(db())}, "2PC recovery finished")


@api.route("/<path:anything>", methods=["GET", "POST", "PUT", "DELETE"])
def unknown(anything):
    raise ApiError("NOT_FOUND", "Unknown API end-point", 404)
