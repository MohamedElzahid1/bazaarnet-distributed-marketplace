"""Distributed transactions with the Two-Phase Commit (2PC) protocol.

The application server acts as the *coordinator*; every database site that
takes part in an operation is a *participant*. MariaDB's XA interface is used
for the participant side:

  Phase 1 (voting)   : on every site  XA START -> work -> XA END -> XA PREPARE
                       A site that cannot do its part (error, lock timeout,
                       failed check) votes NO and the whole transaction aborts.
  Decision           : the COMMIT decision is written to bazaar_central.xa_log
                       *before* any site is told to commit (durable decision).
  Phase 2 (decision) : XA COMMIT on every site (or XA ROLLBACK on abort).

Recovery: if the server crashes between the phases, recover() reads
XA RECOVER on every site and finishes each in-doubt branch according to the
logged decision. If there is no decision yet, recovery logs ABORT *before* it
rolls anything back (presumed abort).

One final decision: xid is the primary key of xa_log and a logged decision is
never overwritten, so the first one wins. The coordinator and recovery (even in
another server process) both obey the logged decision, so one site can never
commit while another rolls back. Recovery also skips transactions that this
process is still running.

Deadlock prevention: participants are always visited in the same global
order (sorted by node name), so two distributed transactions can never wait
for each other in a cycle across sites. A lock-wait timeout is a second line
of defence.
"""
import logging
import threading
import uuid
from collections import OrderedDict

import pymysql

from .protocol import ApiError

log = logging.getLogger("bazaarnet.tpc")

LOCK_ERRORS = {1205, 1213}               # lock wait timeout, deadlock
CONNECTION_ERRORS = {2003, 2006, 2013}   # cannot connect / server gone / lost
XAER_NOTA = 1397     # branch already finished, or still owned by an open connection

_active = set()      # global ids of the 2PC transactions this process is running
_active_lock = threading.Lock()


def translate_db_error(exc: Exception) -> ApiError:
    if isinstance(exc, ApiError):
        return exc
    code = exc.args[0] if getattr(exc, "args", None) else None
    if code in LOCK_ERRORS:
        return ApiError("CONFLICT", "The item or account is busy, please try again")
    if code in CONNECTION_ERRORS:
        return ApiError("NODE_UNAVAILABLE", "A database site is not reachable", 503)
    if code == 1062:                      # duplicate key
        return ApiError("CONFLICT", "A record with the same key already exists")
    if code == 4025:                      # CHECK constraint failed
        return ApiError("CONFLICT", "The operation violates a data constraint")
    log.exception("Unexpected database error", exc_info=exc)
    return ApiError("TRANSACTION_ABORTED", "The transaction was aborted", 503)


def record_decision(db, gtrid, operation, participants, decision, completed=0) -> str:
    """Log a decision unless one exists already. Returns the decision that counts."""
    with db.transaction("central") as cur:
        cur.execute(
            """INSERT INTO xa_log (xid, operation, participants, decision, completed)
               VALUES (%s, %s, %s, %s, %s)
               ON DUPLICATE KEY UPDATE xid = xid""",          # keep the first decision
            (gtrid, operation, participants, decision, completed))
        # FOR UPDATE reads the latest committed row, not an older snapshot
        cur.execute("SELECT decision FROM xa_log WHERE xid = %s FOR UPDATE", (gtrid,))
        final = cur.fetchone()["decision"]
    return final


class DistributedTransaction:
    """Collects work for several sites, then commits it atomically."""

    def __init__(self, db, operation: str):
        self.db = db
        self.operation = operation
        self.work = OrderedDict()      # node -> [fn(cursor), ...]
        self.gtrid = "bzn-" + uuid.uuid4().hex

    def on(self, node: str, fn):
        self.work.setdefault(node, []).append(fn)
        return self

    @property
    def nodes(self):
        return sorted(self.work)       # global ordering (deadlock prevention)

    # ------------------------------------------------------------------ run
    def run(self):
        if len(self.work) == 1:
            return self._run_local(self.nodes[0])
        with _active_lock:
            _active.add(self.gtrid)
        try:
            return self._run_2pc()
        finally:
            with _active_lock:
                _active.discard(self.gtrid)

    def _run_local(self, node):
        try:
            with self.db.transaction(node) as cur:
                for fn in self.work[node]:
                    fn(cur)
        except Exception as exc:
            raise translate_db_error(exc) from exc

    def _run_2pc(self):
        conns, state = {}, {}
        try:
            # ---------------- Phase 1: voting -------------------------------
            for node in self.nodes:
                conn = self.db.connect(node, autocommit=True)
                conns[node] = conn
                cur = conn.cursor()
                cur.execute("XA START %s, %s", (self.gtrid, node))
                state[node] = "ACTIVE"
                for fn in self.work[node]:
                    fn(cur)
                cur.execute("XA END %s, %s", (self.gtrid, node))
                state[node] = "IDLE"
                cur.execute("XA PREPARE %s, %s", (self.gtrid, node))
                state[node] = "PREPARED"          # this site voted YES
        except Exception as exc:
            self._abort(conns, state)
            raise translate_db_error(exc) from exc

        # ---------------- Decision: make COMMIT durable ---------------------
        try:
            decision = self._decide_commit()
        except ApiError:                  # never sent to the log, so it is safe to abort
            self._abort(conns, state)
            raise
        except Exception as exc:
            # The log may or may not contain COMMIT, so rolling back could be wrong.
            # Leave the branches prepared: recover() finishes them.
            log.error("Decision unknown for %s, left for recovery", self.gtrid)
            for conn in conns.values():
                _close(conn)
            raise ApiError("NODE_UNAVAILABLE",
                           "The result is not confirmed yet. Check your account before "
                           "trying again", 503) from exc
        if decision != "COMMIT":          # ABORT was logged first
            self._abort(conns, state)
            raise ApiError("TRANSACTION_ABORTED",
                           "The transaction was cancelled, please try again")

        # ---------------- Phase 2: commit ----------------------------------
        all_done = True
        for node in self.nodes:
            try:
                with conns[node].cursor() as cur:
                    cur.execute("XA COMMIT %s, %s", (self.gtrid, node))
            except Exception:                     # finished later by recover()
                all_done = False
                log.warning("XA COMMIT pending on %s for %s", node, self.gtrid)
        for conn in conns.values():
            _close(conn)
        if all_done:
            self._mark_completed()

    def _abort(self, conns, state):
        for node, conn in conns.items():
            try:
                with conn.cursor() as cur:
                    if state.get(node) == "ACTIVE":
                        cur.execute("XA END %s, %s", (self.gtrid, node))
                    if state.get(node) in ("ACTIVE", "IDLE", "PREPARED"):
                        cur.execute("XA ROLLBACK %s, %s", (self.gtrid, node))
            except Exception:
                pass     # lost connection: the site rolls back an unprepared branch itself
            _close(conn)
        try:
            self._log_decision("ABORT", completed=1)
        except Exception:
            pass         # no COMMIT record means "abort" during recovery

    def _decide_commit(self) -> str:
        """Log COMMIT and return the final decision (ABORT if that was logged first).

        Raises ApiError if the log was never reached, or the database error if
        it is unknown whether COMMIT was saved."""
        try:
            return self._log_decision("COMMIT")
        except ApiError:
            raise                         # could not connect: nothing was sent
        except Exception as exc:
            log.warning("No reply when logging COMMIT for %s, checking the log", self.gtrid)
            try:
                # returns COMMIT if the first attempt was saved, otherwise saves ABORT
                return self._log_decision("ABORT", completed=1)
            except Exception:
                raise exc from None       # still unknown

    def _log_decision(self, decision, completed=0) -> str:
        return record_decision(self.db, self.gtrid, self.operation, ",".join(self.nodes),
                               decision, completed)

    def _mark_completed(self):
        try:
            with self.db.transaction("central") as cur:
                cur.execute("UPDATE xa_log SET completed = 1 WHERE xid = %s", (self.gtrid,))
        except Exception:
            pass


def _close(conn):
    try:
        conn.close()
    except Exception:
        pass


def recover(db) -> list:
    """Finish in-doubt (prepared) branches left by a crash. Returns actions taken."""
    actions = []
    for node in db.settings.nodes:
        try:
            conn = db.connect(node, autocommit=True)
        except ApiError:
            continue
        try:
            with conn.cursor() as cur:
                cur.execute("XA RECOVER")
                for row in cur.fetchall():
                    data = row["data"]
                    data = data.decode() if isinstance(data, (bytes, bytearray)) else data
                    glen = int(row["gtrid_length"])
                    gtrid, bqual = data[:glen], data[glen:]
                    if not gtrid.startswith("bzn-") or bqual != node:
                        continue
                    with _active_lock:
                        running_here = gtrid in _active
                    if running_here:              # not in doubt
                        continue
                    try:
                        decision = record_decision(db, gtrid, "RECOVERY", node, "ABORT",
                                                   completed=1)
                    except Exception:             # no known decision: do not touch the branch
                        log.warning("Cannot get the decision for %s, left in doubt", gtrid)
                        continue
                    verb = "COMMIT" if decision == "COMMIT" else "ROLLBACK"
                    try:
                        cur.execute(f"XA {verb} %s, %s", (gtrid, bqual))
                    except pymysql.err.MySQLError as exc:
                        if exc.args[0] != XAER_NOTA:
                            raise
                        log.info("%s on %s is finished or still in use, skipped", gtrid, node)
                        continue
                    actions.append({"xid": gtrid, "node": node, "action": verb})
                    if verb == "COMMIT":
                        db.query("central", "UPDATE xa_log SET completed = 1 WHERE xid = %s",
                                 (gtrid,))
        finally:
            _close(conn)
    return actions
