"""Private local volume. Only the school synchronizer receives the credential key."""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


def secret(name: str) -> str:
    filename = os.getenv(name + "_FILE")
    if filename:
        return Path(filename).read_text(encoding="ascii").strip()
    return os.environ[name]


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


DEFAULT_REMINDER = "18:00"


def revision(item: dict[str, Any]) -> str:
    return digest(json.dumps(item, sort_keys=True))[:20]


class Store:
    def __init__(self, path: str, cache_key: str):
        self.path = path
        self.cache = Fernet(cache_key)

    @contextmanager
    def db(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    def init(self) -> None:
        with self.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS account(
                uid INTEGER PRIMARY KEY, secret BLOB NOT NULL, snapshot BLOB,
                updated INTEGER, due INTEGER NOT NULL, error TEXT,
                generation TEXT NOT NULL, candidate BLOB)""")
            db.execute("""CREATE TABLE IF NOT EXISTS pairing(
                uid INTEGER PRIMARY KEY, ticket TEXT UNIQUE, expires INTEGER,
                proof TEXT, pending BLOB)""")

    def connection_stats(self, names: bool = False) -> list[tuple[int, bool, str]]:
        rows = []
        with closing(sqlite3.connect(self.path, timeout=1)) as db:
            db.execute("PRAGMA query_only=ON")
            for uid, blob in db.execute(
                "SELECT uid,snapshot FROM account "
                "WHERE updated IS NOT NULL AND snapshot IS NOT NULL"
            ):
                data = self.decode(uid, blob)
                notices = bool(data.get("notify") or data.get("journal_enabled"))
                rows.append((uid, notices, data.get("school_name", "") if names else ""))
        return rows

    def issue(self, uid: int) -> str:
        code = secrets.token_urlsafe(18)
        with self.db() as db:
            db.execute(
                "INSERT OR REPLACE INTO pairing VALUES(?,?,?,NULL,NULL)",
                (uid, digest(code), int(time.time()) + 600),
            )
        return code

    def stage(self, code: str, login: str, password: str, key: Fernet) -> str:
        proof = secrets.token_urlsafe(16)
        with self.db() as db:
            row = db.execute(
                "SELECT uid FROM pairing WHERE ticket=? AND expires>?", (digest(code), time.time())
            ).fetchone()
            if not row:
                raise ValueError
            encrypted = key.encrypt(json.dumps([row[0], login, password]).encode())
            db.execute(
                "UPDATE pairing SET ticket=NULL,proof=?,pending=? WHERE uid=?",
                (digest(proof), encrypted, row[0]),
            )
        return proof

    def confirm(self, uid: int, proof: str) -> None:
        with self.db() as db:
            row = db.execute(
                "SELECT pending FROM pairing WHERE uid=? AND proof=? AND expires>?",
                (uid, digest(proof), time.time()),
            ).fetchone()
            if not row:
                raise ValueError
            # Only brand-new links confirmed under the new defaults get this marker.
            initial = self.encode(uid, {"items": [], "done": [], "new_link": True})
            db.execute(
                "INSERT INTO account VALUES(?,?,?,NULL,0,NULL,?,NULL) "
                "ON CONFLICT(uid) DO UPDATE SET candidate=excluded.secret, "
                "generation=excluded.generation,due=0,error=NULL",
                (uid, row[0], initial, secrets.token_hex(16)),
            )
            db.execute("DELETE FROM pairing WHERE uid=?", (uid,))

    def unlink(self, uid: int) -> None:
        with self.db() as db:
            db.execute("DELETE FROM pairing WHERE uid=?", (uid,))
            db.execute("DELETE FROM account WHERE uid=?", (uid,))

    def resume_journals(self) -> None:
        """Recreate in-memory feedback sessions after startup, respecting login cooldown."""
        now = int(time.time())
        with self.db() as db:
            rows = db.execute(
                "SELECT uid,snapshot FROM account WHERE error IS NULL AND candidate IS NULL "
                "AND updated IS NOT NULL AND snapshot IS NOT NULL AND due>?",
                (now,),
            ).fetchall()
            for uid, snapshot in rows:
                try:
                    enabled = self.decode(uid, snapshot).get("journal_enabled")
                except (InvalidToken, ValueError, TypeError):
                    continue
                if enabled:
                    self._wake(db, uid, now)

    @staticmethod
    def _wake(db: sqlite3.Connection, uid: int, now: int) -> None:
        db.execute(
            "UPDATE account SET due=min(due,max(?,updated+60)) "
            "WHERE uid=? AND updated IS NOT NULL AND error IS NULL AND candidate IS NULL",
            (now, uid),
        )

    def claim(self) -> sqlite3.Row | None:
        now = int(time.time())
        with self.db() as db:
            db.execute("DELETE FROM pairing WHERE expires<=?", (now,))
            row: sqlite3.Row | None = db.execute(
                "SELECT uid,coalesce(candidate,secret) AS secret,generation FROM account "
                "WHERE due<=? "
                "AND error IS NOT 'login' AND error IS NOT 'pupil' ORDER BY due LIMIT 1",
                (now,),
            ).fetchone()
            if row:
                db.execute("UPDATE account SET due=? WHERE uid=?", (now + 1800, row["uid"]))
            return row

    def read(self, uid: int, mark: str = "", day: str | None = None) -> dict[str, Any] | None:
        with self.db() as db:
            row = db.execute("SELECT * FROM account WHERE uid=?", (uid,)).fetchone()
            if not row:
                return None
            data = self.decode(uid, row["snapshot"])
            if mark:
                action, token = mark.split(":")
                if action not in ("done", "undo") or not any(
                    i["day"] == day and revision(i) == token and not i["submitted"]
                    for i in data["items"]
                ):
                    raise ValueError
                done = set(data["done"])
                (done.add if action == "done" else done.discard)(token)
                data["done"] = sorted(done)
                db.execute(
                    "UPDATE account SET snapshot=? WHERE uid=?", (self.encode(uid, data), uid)
                )
            return dict(data, updated=row["updated"], error=row["error"])

    def timetable_candidates(self) -> list[tuple[int, str, int]]:
        with self.db() as db:
            return [
                (row["uid"], row["generation"], row["updated"])
                for row in db.execute(
                    "SELECT uid,generation,updated FROM account WHERE error IS NULL "
                    "AND candidate IS NULL AND updated BETWEEN ? AND ?",
                    (int(time.time()) - 2100, int(time.time())),
                )
            ]

    def timetable_state(
        self, uid: int, generation: str, updated: int, binding: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        if not 0 <= int(time.time()) - updated <= 2100:
            return None
        with self.db() as db:
            row = db.execute(
                "SELECT snapshot FROM account WHERE uid=? AND generation=? AND updated=? "
                "AND error IS NULL AND candidate IS NULL",
                (uid, generation, updated),
            ).fetchone()
            if not row:
                return None
            data = self.decode(uid, row[0])
            if binding is not None:
                data["import_state"] = binding
                db.execute(
                    "UPDATE account SET snapshot=? WHERE uid=?", (self.encode(uid, data), uid)
                )
            return data

    def notifications(self, uid: int, enabled: bool) -> None:
        self._preference(uid, "notify", enabled)

    def journal_notifications(self, uid: int, enabled: bool) -> None:
        self._preference(uid, "journal_enabled", enabled)

    def reminder(self, uid: int, value: str) -> None:
        if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
            raise ValueError
        self._preference(uid, "reminder_time", value)

    def _preference(self, uid: int, name: str, value: str | bool) -> None:
        with self.db() as db:
            row = db.execute(
                "SELECT snapshot FROM account WHERE uid=? AND updated IS NOT NULL", (uid,)
            ).fetchone()
            if not row or not row[0]:
                raise ValueError
            data = self.decode(uid, row[0])
            if name == "journal_enabled" and value and not data.get(name):
                self._wake(db, uid, int(time.time()))
            data[name] = value
            if name == "journal_enabled" and not value:
                data.pop("journal", None)
                data.pop("summary", None)
            db.execute("UPDATE account SET snapshot=? WHERE uid=?", (self.encode(uid, data), uid))

    def update_notes(self, uid: int, generation: str, entries: dict[str, str] | None) -> bool:
        from .journal import advance

        now = int(time.time())
        with self.db() as db:
            row = db.execute(
                "SELECT snapshot FROM account WHERE uid=? AND generation=? "
                "AND error IS NULL AND candidate IS NULL AND updated BETWEEN ? AND ?",
                (uid, generation, now - 1800, now),
            ).fetchone()
            if not row:
                return False
            data = self.decode(uid, row[0])
            if not data.get("journal_enabled"):
                return False
            if entries is not None:
                journal = data.setdefault("journal", {})
                journal["notes"] = advance(journal, {"notes": entries}, now)["notes"]
                db.execute(
                    "UPDATE account SET snapshot=? WHERE uid=?", (self.encode(uid, data), uid)
                )
            return True

    def encode(self, uid: int, data: dict[str, Any]) -> bytes:
        return self.cache.encrypt(json.dumps([uid, data]).encode())

    def decode(self, uid: int, blob: bytes | None) -> dict[str, Any]:
        if blob is None:
            return {"items": [], "done": []}
        owner, data = json.loads(self.cache.decrypt(blob))
        if uid != owner:
            raise ValueError
        return dict(data)

    def finish(self, claim: sqlite3.Row, result: dict[str, Any] | None, error: str | None) -> None:
        uid = claim["uid"]
        with self.db() as db:
            row = db.execute(
                "SELECT snapshot,candidate,updated FROM account WHERE uid=? AND generation=?",
                (uid, claim["generation"]),
            ).fetchone()
            if not row:
                return
            if result is None:
                if row["candidate"] and error == "login" and row["updated"] is not None:
                    db.execute(
                        "UPDATE account SET candidate=NULL,error='reconnect' WHERE uid=?", (uid,)
                    )
                else:
                    db.execute("UPDATE account SET error=? WHERE uid=?", (error, uid))
                return
            old = self.decode(uid, row[0])
            if old.get("pupil") and old["pupil"] != result.get("pupil"):
                db.execute("UPDATE account SET error='pupil',candidate=NULL WHERE uid=?", (uid,))
                return
            from .journal import advance

            updates = result.get("school_updates", {})
            result = {k: v for k, v in result.items() if k != "school_updates"}
            if old.get("pupil") and "holiday_ranges" in old:
                result.setdefault("holiday_ranges", old["holiday_ranges"])
            # A reconnect keeps the last successful snapshot, including explicit opt-outs.
            first_sync = old.get("new_link") is True and row["updated"] is None
            journal_enabled = old.get("journal_enabled", first_sync)
            if journal_enabled:
                result["summary"] = updates.get("summary", {})
                result["journal"] = advance(old.get("journal", {}), updates, int(time.time()))
            current = {revision(item) for item in result["items"]}
            done = sorted(set(old["done"]) & current)
            db.execute(
                "UPDATE account SET snapshot=?,updated=?,error=NULL, "
                "secret=coalesce(candidate,secret),candidate=NULL WHERE uid=?",
                (
                    self.encode(
                        uid,
                        dict(
                            result,
                            done=done,
                            journal_enabled=journal_enabled,
                            notify=old.get("notify", first_sync),
                            reminder_time=old.get("reminder_time", DEFAULT_REMINDER),
                            import_state=old.get("import_state"),
                        ),
                    ),
                    int(time.time()),
                    uid,
                ),
            )
