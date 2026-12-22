import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from .analysis import Report, compare_reports
from .reports import directory

WEEK = timedelta(days=7)


@contextmanager
def database():
    db = sqlite3.connect(directory() / "weekly.sqlite", timeout=1)
    try:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS series(key TEXT PRIMARY KEY, query TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS schedules(key TEXT PRIMARY KEY, due TEXT);
        CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY,key TEXT,slot TEXT,state TEXT,snapshot INTEGER, UNIQUE(key,slot));
        CREATE TABLE IF NOT EXISTS snapshots(id INTEGER PRIMARY KEY,key TEXT,full INTEGER,previous INTEGER,body TEXT);
        CREATE INDEX IF NOT EXISTS history ON snapshots(key,full,id);
        CREATE TABLE IF NOT EXISTS items(snapshot INTEGER,article TEXT,position INTEGER,body TEXT,PRIMARY KEY(snapshot,article));
        """)
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


def key(query, dest):
    return f"v1/popular/RUB/50/{dest}/" + " ".join(query.casefold().split())


def latest(db, k, full=False):
    record = db.execute(
        "SELECT id,body FROM snapshots WHERE key=? AND full>=? ORDER BY id DESC LIMIT 1",
        (k, int(full)),
    ).fetchone()
    return (
        (record[0], Report.model_validate_json(record[1])) if record else (None, None)
    )


def schedule(db, k, query, action, slot=None):
    db.execute("INSERT OR IGNORE INTO series VALUES (?,?)", (k, query))
    rec = db.execute("SELECT due FROM schedules WHERE key=?", (k,)).fetchone()
    due = datetime.fromisoformat(rec[0]) if rec and rec[0] else None
    now = datetime.now(UTC)
    if slot and (not due or due.isoformat() != slot or due > now):
        raise ValueError
    if action == "disable":
        due = None
    elif slot:
        due += WEEK * ((now - due) // WEEK + 1)
    elif action == "enable" and not due:
        due = now + WEEK
    db.execute(
        "INSERT OR REPLACE INTO schedules VALUES (?,?)",
        (k, due.isoformat() if due else None),
    )
    return due


def save(db, k, r, slot=None):
    snapshot = None
    if r.products:
        prev, old = latest(db, k, True)
        if old:
            r.diff = compare_reports(r, old)
            if r.diff.prices_rub is None or r.diff.seller_ids_after is None:
                r.warnings.append(
                    "Недостаточное покрытие для части изменений. Нет данных по несопоставимым метрикам."
                )
        else:
            r.message += " Нет предыдущей полной выдачи для сравнения."
        if r.received < 50:
            r.warnings.append(
                "Неполная выдача не заменяет базу. Выбытие не определено."
            )
        snapshot = db.execute(
            "INSERT INTO snapshots(key,full,previous,body) VALUES (?,?,?,?)",
            (k, r.received == 50, prev, r.model_dump_json()),
        ).lastrowid
        db.executemany(
            "INSERT INTO items VALUES (?,?,?,?)",
            [
                (snapshot, p.article, i, p.model_dump_json())
                for i, p in enumerate(r.products, 1)
            ],
        )
    db.execute(
        "INSERT INTO runs(key,slot,state,snapshot) VALUES (?,?,?,?)",
        (k, slot, r.status, snapshot),
    )
    return bool(snapshot)


def pending(dest):
    with database() as db:
        return [
            (q, due)
            for k, q, due in db.execute(
                "SELECT key,query,due FROM schedules JOIN series USING(key) WHERE due<=?",
                (datetime.now(UTC).isoformat(),),
            )
            if k == key(q, dest)
        ]
