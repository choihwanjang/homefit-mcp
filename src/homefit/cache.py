"""Bounded SQLite cache for public government responses only; never stores API keys."""
import hashlib
import json
import logging
import sqlite3
import tempfile
import time
from pathlib import Path

log = logging.getLogger("homefit.cache")

# 캐시 파일을 둘 곳에 쓸 수 없을 때(읽기 전용 파일 시스템, 다른 사용자 번호로 도는 컨테이너) 검색이 멈추지 않게
# 임시 폴더 → 메모리 순으로 물러난다. 메모리 DB는 연결이 하나라도 열려 있어야 유지되므로 하나를 잡아 둔다.
MEMORY_URI = "file:homefit_public_cache?mode=memory&cache=shared"
_MEMORY_KEEPALIVE: sqlite3.Connection | None = None
_WARNED: set[str] = set()
STALE_GRACE = 14 * 86400   # 보관 기간이 지난 응답을 이만큼 더 남겨 둔다(새로 받지 못했을 때만 쓴다)
STORAGE = {"mode": "unset", "path": ""}   # get_server_info가 어디에 캐시하는지 보여 준다


class PublicCache:
    def __init__(self, path: Path):
        global _MEMORY_KEEPALIVE
        self.uri = False
        for candidate in (path, Path(tempfile.gettempdir()) / "homefit" / path.name):
            try:
                candidate.parent.mkdir(parents=True, exist_ok=True)
                self.path = candidate
                self._prepare()
                STORAGE.update(mode="file" if candidate == path else "temp", path=str(candidate))
                return
            except (OSError, sqlite3.Error) as error:
                if str(candidate) not in _WARNED:
                    log.warning("캐시 파일 %s를 쓸 수 없어 다음 위치로 넘어갑니다: %s", candidate, type(error).__name__)
                    _WARNED.add(str(candidate))
        self.path, self.uri = MEMORY_URI, True
        if _MEMORY_KEEPALIVE is None:
            _MEMORY_KEEPALIVE = self.connect()
        self._prepare()
        STORAGE.update(mode="memory", path="")

    def _prepare(self):
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS responses (key TEXT PRIMARY KEY, expires REAL, payload TEXT)")
            db.execute("DELETE FROM responses WHERE expires < ?", (time.time() - STALE_GRACE,))
            # 시군구 시세 색인: 어느 시군구부터 볼지 정하는 데만 쓴다(판정·표시에는 쓰지 않는다).
            db.execute("CREATE TABLE IF NOT EXISTS region_index (code TEXT, house_type TEXT, deal TEXT, area_band TEXT,"
                       " month TEXT, q25 REAL, median REAL, deals INTEGER, dep_q25 REAL,"
                       " PRIMARY KEY (code, house_type, deal, area_band, month))")
            # 학교알리미 공시 값(시군구·학교급마다 학교별 한 줄)과 '어느 시군구·학교급을 언제 받았는지' 표시.
            # 예전 모양(region 열 없음)은 캐시라서 버리고 새로 만든다(다시 채우는 데 시군구마다 0.1초).
            columns = [row[1] for row in db.execute("PRAGMA table_info(school_facts)")]
            if columns and "region" not in columns:
                db.execute("DROP TABLE school_facts")
                db.execute("DROP TABLE IF EXISTS school_facts_fetch")
            db.execute("CREATE TABLE IF NOT EXISTS school_facts (region TEXT, level TEXT, school_code TEXT, year INTEGER,"
                       " round TEXT, payload_json TEXT, fetched_at REAL, PRIMARY KEY (region, level, school_code))")
            db.execute("CREATE TABLE IF NOT EXISTS school_facts_fetch (region TEXT, level TEXT, year INTEGER,"
                       " source TEXT, fetched_at REAL, PRIMARY KEY (region, level))")

    def connect(self):
        return sqlite3.connect(self.path, timeout=10, uri=self.uri, check_same_thread=False)

    @staticmethod
    def key(namespace, params):
        return hashlib.sha256(json.dumps([namespace, params], sort_keys=True).encode()).hexdigest()

    def get(self, namespace, params):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM responses WHERE key=? AND expires>?",
                             (self.key(namespace, params), time.time())).fetchone()
        return json.loads(row[0]) if row else None

    def get_stale(self, namespace, params):
        """보관 기간이 지났어도 남아 있는 응답(새로 받는 데 실패했을 때의 대체용). 없으면 None."""
        with self.connect() as db:
            row = db.execute("SELECT payload FROM responses WHERE key=?", (self.key(namespace, params),)).fetchone()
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
    def facts_rows(self, region, level):
        """{학교알리미 코드: payload dict}. 그 시군구·학교급의 학교 전부(받은 적이 없으면 빈 dict)."""
        with self.connect() as db:
            rows = db.execute("SELECT school_code, payload_json FROM school_facts WHERE region=? AND level=?",
                              (region, level)).fetchall()
        return {code: json.loads(payload) for code, payload in rows}

    def facts_replace(self, region, level, year, rows, source="lazy"):
        """그 시군구·학교급의 줄을 통째로 바꾼다(한 트랜잭션). 목록에서 사라진 학교(폐교·통합)의 줄이 남지 않는다.
        rows: {학교코드: payload}. 학교가 하나도 없어도 '받았다'는 표시는 남긴다."""
        now = time.time()
        with self.connect() as db:   # with 블록이 끝나면 한꺼번에 확정하고, 예외가 나면 모두 되돌린다
            db.execute("DELETE FROM school_facts WHERE region=? AND level=?", (region, level))
            db.executemany("INSERT INTO school_facts VALUES (?, ?, ?, ?, ?, ?, ?)",
                           [(region, level, code, year, source, json.dumps(payload, ensure_ascii=False), now)
                            for code, payload in rows.items()])
            db.execute("INSERT OR REPLACE INTO school_facts_fetch VALUES (?, ?, ?, ?, ?)",
                       (region, level, year, source, now))

    def facts_marker(self, region, level):
        with self.connect() as db:
            row = db.execute("SELECT year, source, fetched_at FROM school_facts_fetch WHERE region=? AND level=?",
                             (region, level)).fetchone()
        return {"year": row[0], "source": row[1], "fetched_at": row[2]} if row else None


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
