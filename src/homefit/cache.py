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
            # 시군구 시세 색인: 어느 시군구부터 볼지 정하는 데만 쓴다(판정·표시에는 쓰지 않는다).
            db.execute("CREATE TABLE IF NOT EXISTS region_index (code TEXT, house_type TEXT, deal TEXT, area_band TEXT,"
                       " month TEXT, q25 REAL, median REAL, deals INTEGER, dep_q25 REAL,"
                       " PRIMARY KEY (code, house_type, deal, area_band, month))")
            # 학교알리미 공시 값(학교마다 한 줄)과 '어느 시군구·학교급을 언제 받았는지' 표시. 학생 수 같은 공시 사실만 담는다.
            db.execute("CREATE TABLE IF NOT EXISTS school_facts (school_code TEXT, level TEXT, year INTEGER, round TEXT,"
                       " payload_json TEXT, fetched_at REAL, PRIMARY KEY (school_code, level))")
            db.execute("CREATE TABLE IF NOT EXISTS school_facts_fetch (region TEXT, level TEXT, year INTEGER,"
                       " source TEXT, fetched_at REAL, PRIMARY KEY (region, level))")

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


    def index_has(self, code, house_type, month) -> bool:
        with self.connect() as db:
            row = db.execute("SELECT 1 FROM region_index WHERE code=? AND house_type=? AND month=? LIMIT 1",
                             (code, house_type, month)).fetchone()
        return row is not None

    def index_put(self, code, house_type, month, rows):
        """rows: (deal, area_band, q25, median, deals, dep_q25). 값이 없는 달도 빈 표시를 남겨 다시 계산하지 않는다."""
        with self.connect() as db:
            db.execute("DELETE FROM region_index WHERE code=? AND house_type=? AND month=?", (code, house_type, month))
            db.execute("INSERT OR REPLACE INTO region_index VALUES (?, ?, ?, '_', ?, NULL, NULL, 0, NULL)",
                       (code, house_type, "-", month))
            db.executemany("INSERT OR REPLACE INTO region_index VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           [(code, house_type, deal, band, month, q25, med, n, dep) for deal, band, q25, med, n, dep in rows])

    def index_status(self, codes, house_types, deal, bands, limit, field="q25"):
        """시군구 코드 → 'ok'(싼 쪽 1/4 ≤ limit) / 'over' / 'unknown'. 가장 최근 달의 값만 본다."""
        out = {}
        column = "dep_q25" if field == "dep_q25" else "q25"
        with self.connect() as db:
            for code in codes:
                marks = ",".join("?" * len(bands)) or "''"
                types = ",".join("?" * len(house_types))
                rows = db.execute(
                    f"SELECT month, {column}, deals FROM region_index WHERE code=? AND deal=? AND deals>0 AND {column} IS NOT NULL"
                    f" AND house_type IN ({types}) AND area_band IN ({marks})",
                    (code, deal, *house_types, *bands)).fetchall()
                if not rows:
                    out[code] = "unknown"
                    continue
                newest = max(r[0] for r in rows)
                values = [r[1] for r in rows if r[0] == newest]
                out[code] = "ok" if min(values) <= limit else "over"
        return out

    # --- 학교알리미 공시 값 ---------------------------------------------------------------
    def facts_get(self, level, codes):
        """{학교코드: payload dict}. 없는 코드는 빠진다."""
        codes = list(codes)
        if not codes:
            return {}
        with self.connect() as db:
            rows = db.execute(
                f"SELECT school_code, payload_json FROM school_facts WHERE level=? AND school_code IN "
                f"({','.join('?' * len(codes))})", (level, *codes)).fetchall()
        return {code: json.loads(payload) for code, payload in rows}

    def facts_put(self, level, year, rows, source="lazy"):
        """rows: {학교코드: payload}. 한 학교는 한 줄만 남기고 새 값으로 바꾼다."""
        now = time.time()
        with self.connect() as db:
            db.executemany("INSERT OR REPLACE INTO school_facts VALUES (?, ?, ?, ?, ?, ?)",
                           [(code, level, year, source, json.dumps(payload, ensure_ascii=False), now)
                            for code, payload in rows.items()])

    def facts_mark(self, region, level, year, source="lazy"):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO school_facts_fetch VALUES (?, ?, ?, ?, ?)",
                       (region, level, year, source, time.time()))

    def facts_marker(self, region, level):
        with self.connect() as db:
            row = db.execute("SELECT year, source, fetched_at FROM school_facts_fetch WHERE region=? AND level=?",
                             (region, level)).fetchone()
        return {"year": row[0], "source": row[1], "fetched_at": row[2]} if row else None

    def facts_all(self, level):
        """(school_code, payload) 전부. 학구도 학교와 잇는 도구가 쓴다."""
        with self.connect() as db:
            rows = db.execute("SELECT school_code, payload_json FROM school_facts WHERE level=?", (level,)).fetchall()
        return [(code, json.loads(payload)) for code, payload in rows]


class MemoryCache:
    """프로세스 메모리에만 두는 작은 캐시(개수·시간 제한). 사용자 장소가 들어가는 값은 여기에만 두고 디스크에 쓰지 않는다."""

    def __init__(self, max_items: int, ttl_seconds: float, clock=time.monotonic):
        self.max_items, self.ttl, self.clock = max_items, ttl_seconds, clock
        self.items: dict = {}

    def get(self, key, default=None):
        entry = self.items.get(key)
        if entry is None:
            return default
        expires, value = entry
        if expires <= self.clock():
            del self.items[key]
            return default
        return value

    def put(self, key, value, ttl: float | None = None):
        ttl = self.ttl if ttl is None else ttl
        if ttl <= 0 or self.max_items <= 0:
            return
        self.items.pop(key, None)
        while len(self.items) >= self.max_items:
            self.items.pop(next(iter(self.items)))  # 가장 먼저 넣은 것부터 버린다
        self.items[key] = (self.clock() + ttl, value)

    def __setitem__(self, key, value):
        self.put(key, value)

    def __len__(self):
        return len(self.items)

    def clear(self):
        self.items.clear()
