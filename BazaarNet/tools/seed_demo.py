"""Fills the marketplace with demo users, items and purchases (for the demo session).

All demo users have the password  Demo@1234
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bazaarnet.config import load_settings          # noqa: E402
from bazaarnet.db import Database                     # noqa: E402
from bazaarnet.services import accounts, items, market  # noqa: E402

PASSWORD = "Demo@1234"
USERS = [  # username, full name, region, deposit
    ("ahmed", "Ahmed Hassan", "Cairo", 20000),
    ("mona", "Mona Adel", "Giza", 30000),
    ("omar", "Omar Khaled", "Alexandria", 25000),
    ("sara", "Sara Mostafa", "Delta", 10000),
]
ITEMS = {  # owner -> (title, description, category_id, price, quantity)
    "ahmed": [("Dell Latitude 5420 Laptop", "Core i5, 16GB RAM, 512GB SSD", 1, 18500, 2),
              ("Introduction to Algorithms (CLRS)", "3rd edition, good condition", 2, 950, 3)],
    "mona": [("Handmade Leather Bag", "Genuine leather, brown", 3, 1200, 5),
             ("Non-stick Cookware Set", "7 pieces", 4, 2300, 2)],
    "omar": [("Samsung Galaxy A54", "128GB, black, with box", 1, 12000, 1),
             ("Football Size 5", "Official size and weight", 5, 450, 10),
             ("Distributed Systems (Tanenbaum)", "3rd edition", 2, 800, 2)],
    "sara": [("LEGO Classic Box", "900 pieces", 6, 1800, 4),
             ("Mountain Bike 26\"", "21 speeds, aluminium frame", 7, 9500, 1)],
}
PURCHASES = [  # buyer, seller, item title, qty
    ("omar", "ahmed", "Introduction to Algorithms (CLRS)", 1),   # cross-site
    ("sara", "mona", "Handmade Leather Bag", 2),                  # cross-site
    ("mona", "ahmed", "Dell Latitude 5420 Laptop", 1),            # same site (node_a)
    ("ahmed", "omar", "Football Size 5", 3),                      # cross-site
    ("sara", "omar", "Distributed Systems (Tanenbaum)", 1),       # same site (node_b)
]


def main():
    db = Database(load_settings())
    users = {}
    for username, name, region, cash in USERS:
        if not db.query_one("central", "SELECT 1 FROM user_directory WHERE username=%s",
                            (username,)):
            accounts.register(db, {"username": username, "email": f"{username}@example.com",
                                   "password": PASSWORD, "full_name": name, "region": region})
        users[username] = accounts.login(db, {"username": username, "password": PASSWORD},
                                         60)["user"]
        accounts.deposit(db, users[username], {"amount": cash})
    listed = {}
    for owner, rows in ITEMS.items():
        for title, desc, cat, price, qty in rows:
            it = items.create_item(db, users[owner], {"title": title, "description": desc,
                                                      "category_id": cat, "price": price,
                                                      "quantity": qty})
            listed[title] = it
    for buyer, seller, title, qty in PURCHASES:
        it = listed[title]
        res = market.purchase(db, users[buyer], {"item_id": it["item_id"],
                                                 "node": users[seller]["home_node"],
                                                 "quantity": qty, "expected_price": it["price"]})
        kind = "2PC" if res["distributed"] else "local"
        print(f"{buyer:6} bought {qty} x {title} from {seller} ({kind})")
    print("Demo data created. Password for every demo user:", PASSWORD)


if __name__ == "__main__":
    main()
