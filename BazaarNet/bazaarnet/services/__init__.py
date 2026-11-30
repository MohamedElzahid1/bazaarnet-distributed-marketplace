"""Business logic of BazaarNet, one module per sub-system."""


def usernames(db, user_ids) -> dict:
    """Look up usernames for a set of user ids in the central directory."""
    ids = sorted({u for u in user_ids if u})
    if not ids:
        return {}
    marks = ",".join(["%s"] * len(ids))
    rows = db.query("central",
                    f"SELECT user_id, username, region FROM user_directory WHERE user_id IN ({marks})",
                    ids)
    return {r["user_id"]: r for r in rows}
