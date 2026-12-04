"""Bounded SQLite cache for public government responses only; never stores API keys."""
import hashlib
import json
import sqlite3
import time
from pathlib import Path


class PublicCache:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS responses (key TEXT PRIMARY KEY, expires REAL, payload TEXT)")
            db.execute("DELETE FROM responses WHERE expires < ?", (time.time(),))

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @staticmethod
    def key(namespace, params):
        return hashlib.sha256(json.dumps([namespace, params], sort_keys=True).encode()).hexdigest()

    def get(self, namespace, params):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM responses WHERE key=? AND expires>?",
                             (self.key(namespace, params), time.time())).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, namespace, params, value, ttl):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO responses VALUES (?, ?, ?)",
                       (self.key(namespace, params), time.time() + ttl, json.dumps(value, ensure_ascii=False)))
