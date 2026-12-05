"""학구도 파일을 읽는 도우미(순수 파이썬, 추가 설치 없음). tools\\build_school_zones.py가 쓴다.

- SHP 다각형 읽기(Polygon·PolygonZ·PolygonM), DBF 읽기(글자 부호 자동 판별: utf-8 → cp949)
- .prj를 읽어 WGS84(경도·위도)로 바꾸기(횡메르카토르 계열과 경위도 좌표계). 몰라보는 좌표계는 --epsg로 고르게 한다.
- 도형 줄이기(Douglas-Peucker, 미터 단위 허용 오차), CSV 읽기, 폴더에서 파일 찾기
"""
from __future__ import annotations

import csv
import io
import math
import re
import struct
import unicodedata
import zipfile
from pathlib import Path


class DataError(Exception):
    """사용자에게 그대로 보여 줄 한국어 메시지를 담는다."""


# ---------------------------------------------------------------------------
# 글자 부호
# ---------------------------------------------------------------------------
def hangul_count(text: str) -> int:
    return sum(1 for ch in text if "가" <= ch <= "힣")


def decode_text(data: bytes, hint: str | None = None) -> tuple[str, str]:
    """(글, 쓴 부호). hint(.cpg 등)가 있으면 먼저 쓰고, 없으면 cp949 → utf-8 순서로 읽는다.
    둘 다 읽히면 한글이 더 많이 나오는 쪽을 고른다(utf-8 글이 cp949로도 우연히 읽히는 경우를 거른다)."""
    if hint:
        name = hint.strip().lower().replace("-", "").replace("_", "")
        enc = {"utf8": "utf-8", "cp949": "cp949", "euckr": "cp949", "949": "cp949"}.get(name, hint.strip())
        try:
            return data.decode(enc), enc
        except (UnicodeDecodeError, LookupError):
            pass
    decoded = []
    for enc in ("cp949", "utf-8-sig"):
        try:
            decoded.append((data.decode(enc), enc))
        except UnicodeDecodeError:
            continue
    if not decoded:
        raise DataError("파일의 글자 부호를 읽을 수 없습니다(cp949·utf-8이 아님).")
    return max(decoded, key=lambda pair: (hangul_count(pair[0]), pair[1] == "cp949"))


# ---------------------------------------------------------------------------
# DBF·SHP
# ---------------------------------------------------------------------------
def read_dbf(data: bytes, hint: str | None = None) -> tuple[list[str], list[dict]]:
    if len(data) < 32:
        raise DataError("DBF 파일이 비어 있거나 깨졌습니다.")
    count, header_len, record_len = struct.unpack("<IHH", data[4:12])
    fields, pos = [], 32
    while pos < header_len - 1 and data[pos] != 0x0D:
        name = data[pos:pos + 11].split(b"\x00")[0]
        fields.append((name, chr(data[pos + 11]), data[pos + 16]))
        pos += 32
    sample = b"".join(name for name, _, _ in fields)
    chunks = []
    for index in range(count):
        start = header_len + index * record_len
        record = data[start:start + record_len]
        if len(record) < record_len:
            break
        chunks.append(record)
    _, encoding = decode_text(sample + b"".join(chunks[:2000]), hint)
    names = [name.decode(encoding, errors="replace").strip() for name, _, _ in fields]
    rows = []
    for record in chunks:
        if record[:1] == b"*":
            continue
        row, offset = {}, 1
        for (_, kind, length), name in zip(fields, names, strict=True):
            raw = record[offset:offset + length]
            offset += length
            text = raw.decode(encoding, errors="replace").strip()
            if kind in ("N", "F") and text:
                try:
                    number = float(text)
                    text = str(int(number)) if number.is_integer() else text
                except ValueError:
                    pass
            row[name] = text
        rows.append(row)
    return names, rows


def signed_area(ring) -> float:
    return sum(ring[i][0] * ring[(i + 1) % len(ring)][1] - ring[(i + 1) % len(ring)][0] * ring[i][1]
               for i in range(len(ring))) / 2


def group_rings(rings: list[list[tuple[float, float]]]):
    """SHP 고리 목록 → 다각형 목록([바깥 고리, 구멍...]). ESRI 규칙: 시계 방향이 바깥, 반시계 방향이 구멍."""
    from homefit.schools import ring_contains  # 계산식은 서버와 같은 것을 쓴다
    polygons: list[list] = []
    holes = []
    for ring in rings:
        if len(ring) < 4:
            continue
        if signed_area(ring) <= 0:   # 시계 방향(y가 위로 갈 때 음수) = 바깥
            polygons.append([ring])
        else:
            holes.append(ring)
    for hole in holes:
        x, y = hole[0]
        owner = next((poly for poly in polygons if ring_contains(poly[0], x, y)), None)
        if owner is None:
            owner = polygons[-1] if polygons else None
        if owner is not None:
            owner.append(hole)
        else:
            polygons.append([hole[::-1]])   # 바깥 고리가 하나도 없으면 방향이 뒤집힌 파일이다. 바깥으로 본다.
    return polygons


def read_shp(data: bytes) -> list[list[list[list[tuple[float, float]]]]]:
    """레코드마다 다각형 목록. 다각형이 아닌 도형이 있으면 오류로 알린다."""
    if len(data) < 100:
        raise DataError("SHP 파일이 비어 있거나 깨졌습니다.")
    pos, records = 100, []
    while pos + 8 <= len(data):
        length = struct.unpack(">i", data[pos + 4:pos + 8])[0] * 2
        body = data[pos + 8:pos + 8 + length]
        pos += 8 + length
        if len(body) < 4:
            break
        kind = struct.unpack("<i", body[:4])[0]
        if kind == 0:
            records.append([])
            continue
        if kind not in (5, 15, 25):
            raise DataError(f"SHP 도형 종류 {kind}는 다각형(5·15·25)이 아닙니다. 통학구역 다각형 파일이 맞는지 확인하세요.")
        parts, points = struct.unpack("<ii", body[36:44])
        starts = list(struct.unpack(f"<{parts}i", body[44:44 + 4 * parts])) + [points]
        base = 44 + 4 * parts
        coords = [struct.unpack("<dd", body[base + 16 * i:base + 16 * i + 16]) for i in range(points)]
        records.append(group_rings([coords[starts[i]:starts[i + 1]] for i in range(parts)]))
    return records


# ---------------------------------------------------------------------------
# 좌표계
# ---------------------------------------------------------------------------
WGS84 = (6378137.0, 1 / 298.257223563)
GRS80 = (6378137.0, 1 / 298.257222101)
BESSEL = (6377397.155, 1 / 299.1528128)
# 동경(Tokyo/Korean 1985) 측지계 → WGS84 이동값(3변수 근사, 한반도에서 수 m 안쪽)
BESSEL_SHIFT = (-146.43, 507.89, 681.46)

# EPSG 번호 → (타원체, 중앙 경선, 기준 위도, 축척, 가짜 동쪽, 가짜 북쪽, 측지계 이동)
PRESETS = {
    5186: (GRS80, 127.0, 38.0, 1.0, 200000.0, 600000.0, None),
    5185: (GRS80, 125.0, 38.0, 1.0, 200000.0, 600000.0, None),
    5187: (GRS80, 129.0, 38.0, 1.0, 200000.0, 600000.0, None),
    5188: (GRS80, 131.0, 38.0, 1.0, 200000.0, 600000.0, None),
    5181: (GRS80, 127.0, 38.0, 1.0, 200000.0, 500000.0, None),
    5179: (GRS80, 127.5, 38.0, 0.9996, 1000000.0, 2000000.0, None),
    5174: (BESSEL, 127.0028902777778, 38.0, 1.0, 200000.0, 500000.0, BESSEL_SHIFT),
    2097: (BESSEL, 127.0028902777778, 38.0, 1.0, 200000.0, 500000.0, BESSEL_SHIFT),
    5178: (BESSEL, 127.5, 38.0, 0.9996, 1000000.0, 2000000.0, BESSEL_SHIFT),
    4326: None,
    4737: None,
}


def meridian_arc(a, e2, phi):
    return a * ((1 - e2 / 4 - 3 * e2 ** 2 / 64 - 5 * e2 ** 3 / 256) * phi
                - (3 * e2 / 8 + 3 * e2 ** 2 / 32 + 45 * e2 ** 3 / 1024) * math.sin(2 * phi)
                + (15 * e2 ** 2 / 256 + 45 * e2 ** 3 / 1024) * math.sin(4 * phi)
                - (35 * e2 ** 3 / 3072) * math.sin(6 * phi))


def tm_inverse(x, y, spec):
    """횡메르카토르 역변환(Snyder). 평면 좌표(m) → 그 타원체의 (경도, 위도) 도."""
    (a, f), lon0, lat0, k0, fe, fn, _ = spec
    e2 = 2 * f - f * f
    ep2 = e2 / (1 - e2)
    m = meridian_arc(a, e2, math.radians(lat0)) + (y - fn) / k0
    mu = m / (a * (1 - e2 / 4 - 3 * e2 ** 2 / 64 - 5 * e2 ** 3 / 256))
    e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
    phi1 = (mu + (3 * e1 / 2 - 27 * e1 ** 3 / 32) * math.sin(2 * mu) + (21 * e1 ** 2 / 16 - 55 * e1 ** 4 / 32)
            * math.sin(4 * mu) + (151 * e1 ** 3 / 96) * math.sin(6 * mu) + (1097 * e1 ** 4 / 512) * math.sin(8 * mu))
    s, c, t = math.sin(phi1), math.cos(phi1), math.tan(phi1)
    c1, t1 = ep2 * c * c, t * t
    n1 = a / math.sqrt(1 - e2 * s * s)
    r1 = a * (1 - e2) / (1 - e2 * s * s) ** 1.5
    d = (x - fe) / (n1 * k0)
    phi = phi1 - (n1 * t / r1) * (d ** 2 / 2 - (5 + 3 * t1 + 10 * c1 - 4 * c1 ** 2 - 9 * ep2) * d ** 4 / 24
                                  + (61 + 90 * t1 + 298 * c1 + 45 * t1 ** 2 - 252 * ep2 - 3 * c1 ** 2) * d ** 6 / 720)
    lam = (d - (1 + 2 * t1 + c1) * d ** 3 / 6
           + (5 - 2 * c1 + 28 * t1 - 3 * c1 ** 2 + 8 * ep2 + 24 * t1 ** 2) * d ** 5 / 120) / c
    return lon0 + math.degrees(lam), math.degrees(phi)


def datum_shift(lon, lat, source, shift):
    """타원체 source의 (경도, 위도)에 3변수 이동을 더해 WGS84 (경도, 위도)로."""
    a, f = source
    e2 = 2 * f - f * f
    phi, lam = math.radians(lat), math.radians(lon)
    n = a / math.sqrt(1 - e2 * math.sin(phi) ** 2)
    x, y, z = n * math.cos(phi) * math.cos(lam) + shift[0], n * math.cos(phi) * math.sin(lam) + shift[1], \
        n * (1 - e2) * math.sin(phi) + shift[2]
    aw, fw = WGS84
    e2w = 2 * fw - fw * fw
    p = math.hypot(x, y)
    phi2 = math.atan2(z, p * (1 - e2w))
    for _ in range(6):
        nw = aw / math.sqrt(1 - e2w * math.sin(phi2) ** 2)
        phi2 = math.atan2(z + e2w * nw * math.sin(phi2), p)
    return math.degrees(math.atan2(y, x)), math.degrees(phi2)


class Projection:
    """평면 좌표 → WGS84 경도·위도."""

    def __init__(self, spec, label, geographic_shift=None):
        self.spec, self.label, self.geographic_shift = spec, label, geographic_shift

    def to_wgs84(self, x, y):
        if self.spec is None:
            return datum_shift(x, y, BESSEL, self.geographic_shift) if self.geographic_shift else (x, y)
        lon, lat = tm_inverse(x, y, self.spec)
        if self.spec[6]:
            lon, lat = datum_shift(lon, lat, self.spec[0], self.spec[6])
        return lon, lat


def number_after(text: str, name: str, default=None):
    match = re.search(rf'PARAMETER\["{name}",\s*(-?[\d.eE+-]+)', text, re.IGNORECASE)
    return float(match.group(1)) if match else default


def is_bessel(text: str) -> bool:
    """타원체가 Bessel 1841이면 동경 측지계(WGS84와 수백 m 어긋남)다. 이름이 아니라 타원체 값으로 판별한다."""
    spheroid = re.search(r'SPHEROID\["([^"]*)",\s*([\d.]+)', text, re.IGNORECASE)
    if spheroid:
        return abs(float(spheroid.group(2)) - BESSEL[0]) < 5 or "bessel" in spheroid.group(1).lower()
    return bool(re.search(r"bessel", text, re.IGNORECASE))


def projection_from_prj(prj: str | None, epsg: int | None = None) -> Projection:
    """.prj 글(ESRI WKT)을 읽어 변환기를 만든다. epsg를 주면 그 값이 우선이다."""
    if epsg is not None:
        if epsg not in PRESETS:
            raise DataError(f"--epsg {epsg}는 지원하지 않습니다. 지원: {', '.join(str(k) for k in PRESETS)}")
        return Projection(PRESETS[epsg], f"EPSG:{epsg}")
    if not prj or not prj.strip():
        raise DataError(".prj(좌표계) 파일이 없습니다. 좌표계를 알면 --epsg 5186(중부원점 GRS80)·5179(UTM-K)·5181·5174 중 하나로 알려 주세요.")
    text = prj.strip()
    if not re.search(r"PROJCS", text, re.IGNORECASE):
        if re.search(r"GEOGCS", text, re.IGNORECASE):
            bessel = is_bessel(text)
            return (Projection(None, "경위도(WGS84)") if not bessel
                    else Projection(None, "경위도(Bessel)", BESSEL_SHIFT))
        raise DataError(".prj를 해석하지 못했습니다. --epsg로 좌표계를 알려 주세요.")
    if not re.search(r"Transverse_Mercator|Gauss_Kruger|Transverse Mercator", text, re.IGNORECASE):
        raise DataError("이 좌표계(횡메르카토르가 아님)는 지원하지 않습니다. --epsg로 알려 주세요: " + text[:80])
    spheroid = re.search(r'SPHEROID\["[^"]*",\s*([\d.]+),\s*([\d.]+)', text, re.IGNORECASE)
    if not spheroid:
        raise DataError(".prj에서 타원체를 찾지 못했습니다. --epsg로 좌표계를 알려 주세요.")
    ellipsoid = (float(spheroid.group(1)), 1 / float(spheroid.group(2)))
    bessel = is_bessel(text)
    spec = (ellipsoid, number_after(text, "Central_Meridian", 127.0), number_after(text, "Latitude_Of_Origin", 38.0),
            number_after(text, "Scale_Factor", 1.0), number_after(text, "False_Easting", 200000.0),
            number_after(text, "False_Northing", 600000.0), BESSEL_SHIFT if bessel else None)
    return Projection(spec, re.search(r'PROJCS\["([^"]*)"', text, re.IGNORECASE).group(1))


KOREA_BOX = (123.5, 132.5, 32.0, 39.5)   # 경도 최소·최대, 위도 최소·최대(제주 남쪽 바다 경계가 32.4대까지 내려옴)


def in_korea(lon, lat) -> bool:
    return KOREA_BOX[0] <= lon <= KOREA_BOX[1] and KOREA_BOX[2] <= lat <= KOREA_BOX[3]


# ---------------------------------------------------------------------------
# 도형 줄이기
# ---------------------------------------------------------------------------
def simplify_ring(ring, tolerance_m: float):
    """Douglas-Peucker. 허용 오차는 미터(그 위도에서 경도·위도 도를 미터로 환산해 잰다)."""
    if len(ring) <= 5 or tolerance_m <= 0:
        return ring
    lat = ring[0][1]
    kx, ky = 111320 * math.cos(math.radians(lat)), 110540
    pts = [(x * kx, y * ky) for x, y in ring]
    closed = pts[0] == pts[-1]
    if closed:
        pts, ring = pts[:-1], ring[:-1]
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        lo, hi = stack.pop()
        (x1, y1), (x2, y2) = pts[lo], pts[hi]
        dx, dy = x2 - x1, y2 - y1
        norm = math.hypot(dx, dy)
        far, far_i = -1.0, None
        for i in range(lo + 1, hi):
            px, py = pts[i]
            dist = (math.hypot(px - x1, py - y1) if norm == 0
                    else abs(dy * (px - x1) - dx * (py - y1)) / norm)
            if dist > far:
                far, far_i = dist, i
        if far_i is not None and far > tolerance_m:
            keep[far_i] = True
            stack += [(lo, far_i), (far_i, hi)]
    out = [p for p, k in zip(ring, keep, strict=True) if k]
    if closed:
        out.append(out[0])
    return out if len(out) >= 4 else ([*ring, ring[0]] if closed else ring)


# ---------------------------------------------------------------------------
# 파일 찾기와 읽기
# ---------------------------------------------------------------------------
def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def find_files(folder: Path, keywords, suffixes=(".zip", ".shp", ".csv")) -> list[Path]:
    """파일 이름에 keywords 중 하나가 든 파일(하위 폴더 포함). 이름순."""
    found = []
    for path in sorted(folder.rglob("*")):
        if path.is_file() and path.suffix.lower() in suffixes and any(k in nfc(path.name) for k in keywords):
            found.append(path)
    return found


def shape_sets(path: Path) -> list[dict]:
    """파일(zip 또는 .shp)에서 {'shp','dbf','prj','cpg'} 묶음 목록을 꺼낸다."""
    sets = []
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            for shp in [n for n in names if n.lower().endswith(".shp")]:
                stem = shp[:-4]
                lowered = {n.lower(): n for n in names}

                def get(ext, stem=stem, lowered=lowered, archive=archive):
                    found = lowered.get(f"{stem}{ext}".lower())
                    return archive.read(found) if found else None
                sets.append({"shp": archive.read(shp), "dbf": get(".dbf"), "prj": get(".prj"), "cpg": get(".cpg"),
                             "name": shp})
    else:
        stem = path.with_suffix("")

        def read(ext):
            for candidate in (stem.with_suffix(ext), stem.with_suffix(ext.upper())):
                if candidate.exists():
                    return candidate.read_bytes()
            return None
        sets.append({"shp": path.read_bytes(), "dbf": read(".dbf"), "prj": read(".prj"), "cpg": read(".cpg"),
                     "name": path.name})
    if not sets:
        raise DataError(f"{path.name} 안에서 .shp 파일을 찾지 못했습니다.")
    return sets


def read_csv_rows(path: Path) -> list[dict]:
    """CSV(또는 CSV가 든 zip)를 읽어 행 목록으로. 머리글의 공백·BOM은 지운다."""
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            names = [n for n in archive.namelist() if n.lower().endswith(".csv")]
            if not names:
                raise DataError(f"{path.name} 안에서 .csv 파일을 찾지 못했습니다.")
            data = b"".join(archive.read(n) for n in names[:1])
    else:
        data = path.read_bytes()
    text, _ = decode_text(data)
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in reader]


def pick_field(fields, candidates, override: str | None = None) -> str | None:
    """열 이름 찾기: 정확히 같은 것 → 후보가 이름에 든 것 순서. 공백·밑줄·대소문자는 무시한다."""
    def norm(value):
        return re.sub(r"[\s_\-()]", "", nfc(str(value))).upper()
    if override:
        for field in fields:
            if norm(field) == norm(override):
                return field
        raise DataError(f"지정한 열 '{override}'가 없습니다. 있는 열: {', '.join(fields)}")
    table = {norm(f): f for f in fields}
    for cand in candidates:
        if norm(cand) in table:
            return table[norm(cand)]
    for cand in candidates:
        for key, field in table.items():
            if norm(cand) in key:
                return field
    return None
