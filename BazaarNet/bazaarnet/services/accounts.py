"""Account sub-system: registration, login, profile and cash deposits."""
import uuid
from decimal import Decimal

from ..protocol import ApiError
from ..security import (LOCK_MINUTES, MAX_FAILED_LOGINS, hash_password, new_token,
                        token_hash, v_email, v_money, v_password, v_text, v_username,
                        verify_password)
from ..tpc import DistributedTransaction
from . import usernames

MAX_DEPOSIT = Decimal("100000.00")
_DUMMY_HASH = hash_password("timing-protection-0")


def register(db, data: dict) -> dict:
    username = v_username(data.get("username"))
    email = v_email(data.get("email"))
    password = v_password(data.get("password"))
    full_name = v_text(data.get("full_name"), "Full name", 2, 80)
    region = str(data.get("region") or "")
    node = db.node_for_region(region)

    taken = db.query_one("central",
                         "SELECT username = %s AS same_user FROM user_directory "
                         "WHERE username = %s OR email = %s LIMIT 1",
                         (username, username, email))
    if taken:
        if taken["same_user"]:
            raise ApiError("USERNAME_TAKEN", "This username is already taken")
        raise ApiError("EMAIL_TAKEN", "This e-mail is already registered")

    user_id = str(uuid.uuid4())
    pw_hash = hash_password(password)

    # The USER relation is vertically fragmented: identity data goes to the
    # central site, financial data to the regional site -> one atomic 2PC.
    tx = DistributedTransaction(db, "REGISTER")
    tx.on("central", lambda cur: cur.execute(
        """INSERT INTO user_directory (user_id, username, email, password_hash, region, home_node)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (user_id, username, email, pw_hash, region, node)))
    tx.on(node, lambda cur: cur.execute(
        "INSERT INTO accounts (user_id, full_name, balance) VALUES (%s, %s, 0.00)",
        (user_id, full_name)))
    tx.run()
    return {"user_id": user_id, "username": username, "region": region, "home_node": node}


def login(db, data: dict, session_minutes: int) -> dict:
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")
    user = db.query_one(
        "central",
        """SELECT user_id, username, email, password_hash, role, region, home_node,
                  failed_attempts, locked_until > NOW() AS locked
             FROM user_directory WHERE username = %s""", (username,))
    if user is None:
        verify_password(_DUMMY_HASH, password)          # same response time
        raise ApiError("INVALID_CREDENTIALS", "Wrong username or password")
    if user["locked"]:
        raise ApiError("ACCOUNT_LOCKED",
                       f"Too many failed attempts. Try again in {LOCK_MINUTES} minutes")

    if not verify_password(user["password_hash"], password):
        with db.transaction("central") as cur:
            if user["failed_attempts"] + 1 >= MAX_FAILED_LOGINS:
                cur.execute("""UPDATE user_directory SET failed_attempts = 0,
                               locked_until = NOW() + INTERVAL %s MINUTE WHERE user_id = %s""",
                            (LOCK_MINUTES, user["user_id"]))
            else:
                cur.execute("UPDATE user_directory SET failed_attempts = failed_attempts + 1 "
                            "WHERE user_id = %s", (user["user_id"],))
        raise ApiError("INVALID_CREDENTIALS", "Wrong username or password")

    token = new_token()
    with db.transaction("central") as cur:
        cur.execute("UPDATE user_directory SET failed_attempts = 0, locked_until = NULL "
                    "WHERE user_id = %s", (user["user_id"],))
        cur.execute("DELETE FROM sessions WHERE user_id = %s AND expires_at < NOW()",
                    (user["user_id"],))
        cur.execute("""INSERT INTO sessions (token_hash, user_id, expires_at)
                       VALUES (%s, %s, NOW() + INTERVAL %s MINUTE)""",
                    (token_hash(token), user["user_id"], session_minutes))
    return {"token": token, "expires_in_minutes": session_minutes,
            "user": {k: user[k] for k in ("user_id", "username", "email", "role",
                                          "region", "home_node")}}


def logout(db, token_hash_value: str):
    db.query("central", "DELETE FROM sessions WHERE token_hash = %s", (token_hash_value,))


def profile(db, user: dict) -> dict:
    node = user["home_node"]
    acc = db.query_one(node, "SELECT full_name, balance, created_at FROM accounts "
                             "WHERE user_id = %s", (user["user_id"],))
    if acc is None:
        raise ApiError("NOT_FOUND", "Account data not found on its regional site", 404)
    counts = db.query_one(node, """
        SELECT
          (SELECT COUNT(*) FROM items WHERE owner_id = %s AND status = 'FOR_SALE'
                                        AND quantity > 0) AS items_for_sale,
          (SELECT COUNT(*) FROM items WHERE owner_id = %s AND status <> 'REMOVED') AS items_owned,
          (SELECT COUNT(*) FROM transactions WHERE buyer_id = %s) AS purchases,
          (SELECT COUNT(*) FROM transactions WHERE seller_id = %s) AS sales,
          (SELECT COALESCE(SUM(total),0) FROM transactions WHERE seller_id = %s) AS total_earned,
          (SELECT COALESCE(SUM(total),0) FROM transactions WHERE buyer_id = %s) AS total_spent
        """, (user["user_id"],) * 6)
    return {**{k: user[k] for k in ("user_id", "username", "email", "role", "region",
                                    "home_node")},
            "full_name": acc["full_name"], "balance": acc["balance"],
            "member_since": acc["created_at"], **counts}


def deposit(db, user: dict, data: dict) -> dict:
    amount = v_money(data.get("amount"), "Deposit amount")
    if amount > MAX_DEPOSIT:
        raise ApiError("VALIDATION_ERROR", f"A single deposit cannot exceed {MAX_DEPOSIT}")
    deposit_id = str(uuid.uuid4())
    result = {}

    def work(cur):
        cur.execute("SELECT balance FROM accounts WHERE user_id = %s FOR UPDATE",
                    (user["user_id"],))
        row = cur.fetchone()
        if row is None:
            raise ApiError("NOT_FOUND", "Account not found", 404)
        cur.execute("UPDATE accounts SET balance = balance + %s WHERE user_id = %s",
                    (amount, user["user_id"]))
        cur.execute("INSERT INTO deposits (deposit_id, user_id, amount) VALUES (%s, %s, %s)",
                    (deposit_id, user["user_id"], amount))
        result["balance"] = row["balance"] + amount

    DistributedTransaction(db, "DEPOSIT").on(user["home_node"], work).run()
    return {"deposit_id": deposit_id, "amount": amount, "balance": result["balance"]}


def list_deposits(db, user: dict) -> list:
    return db.query(user["home_node"],
                    "SELECT deposit_id, amount, created_at FROM deposits WHERE user_id = %s "
                    "ORDER BY created_at DESC", (user["user_id"],))


def _txns(db, user, column, other_column, other_label):
    rows = db.query(user["home_node"],
                    f"""SELECT t.*, c.name AS category FROM transactions t
                          JOIN categories c ON c.category_id = t.category_id
                         WHERE t.{column} = %s ORDER BY t.created_at DESC""",
                    (user["user_id"],))
    names = usernames(db, [r[other_column] for r in rows])
    for r in rows:
        r[other_label] = names.get(r[other_column], {}).get("username", "?")
    return rows


def purchases(db, user):
    return _txns(db, user, "buyer_id", "seller_id", "seller")


def sales(db, user):
    return _txns(db, user, "seller_id", "buyer_id", "buyer")
