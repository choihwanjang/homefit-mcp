"""학군(통학구역) 기능: 자료 가공 도구, 구역 찾기, 집단별 표시, 문구, 자료 없음 처리.
합성 자료만 쓴다(작은 다각형과 CSV 몇 줄). 외부 호출은 하지 않는다."""
import asyncio
import json
import sqlite3
import struct
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from homefit import schools
from homefit.cache import PublicCache
from homefit.conditions import KST, HomeConditions
from homefit.home_search import search
from homefit.kakao import MapError
from homefit.life import collect_life
from homefit.models import ResolvedLocation
from homefit.report import check_points, life_text, render
from homefit.school_report import school_cell, school_points, school_section
from homefit.schoolinfo import (
    SchoolInfo,
    care_payload,
    elementary_payload,
    graduate_payload,
    merge_rows,
    middle_payload,
)

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

import build_school_zones as builder
import schoolgeo as geo
import schoollink

NOW = datetime(2026, 12, 4, 22, tzinfo=KST)


def square(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


# ---------------------------------------------------------------------------
# 합성 학교 자료(WGS84, 경도 127.00~127.03 · 위도 37.50~37.52)
# ---------------------------------------------------------------------------
def make_db(path, zones, schools_rows, members, links=(), meta=None):
    """zones: (id, kind, name, polygons). schools_rows: dict 목록. members: (zone_id, school_id)."""
    db = sqlite3.connect(path)
    for statement in schools.SCHEMA:
        db.execute(statement)
    for zone_id, kind, name, polygons in zones:
        xs = [x for poly in polygons for ring in poly for x, _ in ring]
        ys = [y for poly in polygons for ring in poly for _, y in ring]
        db.execute("INSERT INTO zone VALUES (?,?,?,?,?,?,?,?,?)",
                   (zone_id, kind, name, "합성교육지원청", min(xs), min(ys), max(xs), max(ys), schools.encode_geom(polygons)))
    for s in schools_rows:
        row = {"founding": "공립", "school_type": "", "branch": "", "status": "운영", "open": 1, "office": "", "address": "",
               **s}
        db.execute("INSERT INTO school VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (row["id"], row["name"], row["level"], row["founding"], row["school_type"], row["branch"],
                    row["status"], row["open"], row["lat"], row["lon"], row["office"], row["address"]))
    db.executemany("INSERT INTO zone_school VALUES (?,?)", list(members))
    db.executemany("INSERT INTO school_link VALUES (?,?,?)", list(links))
    for key, value in {"source_date": "2026-09-20", **(meta or {})}.items():
        db.execute("INSERT INTO meta VALUES (?,?)", (key, str(value)))
    db.commit()
    db.close()


def standard_db(tmp_path, monkeypatch):
    """초등 통학구역 2곳(동쪽·서쪽, 서쪽 안에 구멍), 공동통학구역 1곳, 중학교군, 평준화 고교군."""
    west = [[square(127.000, 37.500, 127.010, 37.520)]]
    east = [[square(127.010, 37.500, 127.020, 37.520)]]
    joint = [[square(127.020, 37.500, 127.030, 37.520)]]
    middle = [[square(127.000, 37.500, 127.030, 37.520)]]
    equalized = [[square(126.990, 37.490, 127.040, 37.530)]]
    rows = [
        {"id": "E1", "name": "아름초등학교", "level": "초", "lat": 37.5101, "lon": 127.0011},
        {"id": "E2", "name": "늘봄초등학교", "level": "초", "lat": 37.5101, "lon": 127.0105},
        {"id": "E3", "name": "해오름초등학교", "level": "초", "lat": 37.5101, "lon": 127.0251},
        {"id": "E4", "name": "달빛초등학교", "level": "초", "lat": 37.5151, "lon": 127.0251},
        {"id": "EX", "name": "휴교초등학교", "level": "초", "lat": 37.5101, "lon": 127.0052, "status": "휴교", "open": 0},
        {"id": "M1", "name": "교문중학교", "level": "중", "lat": 37.5102, "lon": 127.0061},
        {"id": "M2", "name": "구리여자중학교", "level": "중", "lat": 37.5102, "lon": 127.0161},
        {"id": "M3", "name": "인창중학교", "level": "중", "lat": 37.5102, "lon": 127.0261},
        {"id": "M4", "name": "넷째중학교", "level": "중", "lat": 37.5302, "lon": 127.0261},
        {"id": "H1", "name": "한성고등학교", "level": "고", "lat": 37.5103, "lon": 127.0071, "school_type": "일반고"},
        {"id": "H2", "name": "예술고등학교", "level": "고", "lat": 37.5103, "lon": 127.0171, "school_type": "예술고"},
    ]
    members = [("초등통학구역:1", "E1"), ("초등통학구역:1", "EX"), ("초등통학구역:2", "E2"),
               ("초등통학구역:3", "E3"), ("초등통학구역:3", "E4"),
               *[("중학교군:11", m) for m in ("M1", "M2", "M3", "M4")],
               ("고교학교군:21", "H1"), ("고교학교군:21", "H2")]
    zones = [("초등통학구역:1", "초등통학구역", "아름", west), ("초등통학구역:2", "초등통학구역", "늘봄", east),
             ("초등통학구역:3", "초등통학구역", "해오름", joint), ("중학교군:11", "중학교군", "구리 제1학교군", middle),
             ("고교학교군:21", "고교학교군", "구리학교군", equalized)]
    path = tmp_path / "zones.sqlite3"
    make_db(path, zones, rows, members)
    monkeypatch.setenv("HOMEFIT_SCHOOL_ZONES_PATH", str(path))
    schools.reset_for_tests()
    return path


@pytest.fixture(autouse=True)
def reset_school_state():
    schools.reset_for_tests()
    yield
    schools.reset_for_tests()


def pt(lon, lat, name="단지"):
    return {"name": name, "longitude": lon, "latitude": lat}


def family(stage=None, kids=None, **extra):
    return HomeConditions(workplaces=[{"query": "강남역"}], household="가족",
                          family={"stage": stage, "kids": kids} if stage or kids else None, **extra).normalized()[0]


# ---------------------------------------------------------------------------
# 구역 찾기
# ---------------------------------------------------------------------------
def test_point_in_zone_basic(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    db = schools.get_zone_db()
    assert db.zones_at(127.005, 37.51)["초등통학구역"]["name"] == "아름"
    assert db.zones_at(127.015, 37.51)["초등통학구역"]["name"] == "늘봄"
    assert "초등통학구역" not in db.zones_at(127.5, 37.51)


def test_point_in_hole_is_outside_and_multipart_works():
    ring_out, ring_hole = square(0, 0, 10, 10), square(4, 4, 6, 6)
    assert schools.polygon_contains([ring_out, ring_hole], 1, 1)
    assert not schools.polygon_contains([ring_out, ring_hole], 5, 5)
    parts = [[square(0, 0, 1, 1)], [square(5, 5, 6, 6)]]
    assert schools.geom_contains(parts, 5.5, 5.5) and schools.geom_contains(parts, 0.5, 0.5)
    assert not schools.geom_contains(parts, 3, 3)
    assert schools.decode_geom(schools.encode_geom(parts)) == [[[list(p) for p in ring] for ring in poly] for poly in parts]


def test_point_on_shared_border_is_deterministic(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    db = schools.get_zone_db()
    answers = {db.zones_at(127.010, 37.51)["초등통학구역"]["id"] for _ in range(5)}
    assert len(answers) == 1 and answers <= {"초등통학구역:1", "초등통학구역:2"}


def test_overlapping_zones_pick_the_smaller_id(tmp_path):
    zones = [("초등통학구역:9", "초등통학구역", "나중", [[square(0.0, 0.0, 1.0, 1.0)]]),
             ("초등통학구역:2", "초등통학구역", "먼저", [[square(0.0, 0.0, 1.0, 1.0)]])]
    path = tmp_path / "overlap.sqlite3"
    make_db(path, zones, [], [])
    assert schools.ZoneDB(path).zones_at(0.5, 0.5)["초등통학구역"]["id"] == "초등통학구역:2"


def test_elementary_zone_single_school_and_closed_school_is_excluded(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    out = schools.locate(schools.get_zone_db(), [pt(127.005, 37.511)], {"elem_line": True})
    block = out["elementary"]
    assert block["status"] == "zone" and not block["joint"]
    assert [s["name"] for s in block["schools"]] == ["아름초등학교"]   # 휴교 학교는 빠진다
    assert block["schools"][0]["walk_min"] >= 1 and block["schools"][0]["distance_m"] > 0


def test_joint_elementary_zone_lists_all(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    block = schools.locate(schools.get_zone_db(), [pt(127.025, 37.51)], {"elem_line": True})["elementary"]
    assert block["joint"] and {s["name"] for s in block["schools"]} == {"해오름초등학교", "달빛초등학교"}
    assert school_cell({"plan": {"elem_line": True}, "elementary": block}) == "통학구역 해오름초·달빛초(공동)"


def test_complexes_in_different_zones_text(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    block = schools.locate(schools.get_zone_db(), [pt(127.005, 37.51, "가"), pt(127.015, 37.51, "나")],
                           {"elem_line": True, "elem_facts": True})["elementary"]
    assert block["varies"] == ["늘봄초등학교"]
    school = {"plan": {"elem_line": True, "elem_facts": True}, "elementary": block}
    assert school_cell(school) == "통학구역 아름초(단지에 따라 늘봄초)"
    item = {"life": {"school": school}}
    assert any("단지에 따라 통학구역이 아름초와 늘봄초로 갈려요" in text for _, text in school_points(item))


def test_no_zone_falls_back_to_nearest_with_flag(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    # 구역 밖이지만 가까운 학교가 있는 좌표(서쪽 경계 밖)
    out = schools.locate(schools.get_zone_db(), [pt(126.9995, 37.5101)], {"elem_line": True})["elementary"]
    assert out["status"] == "unknown" and out["nearest"]["name"] == "아름초등학교"
    cell = school_cell({"plan": {"elem_line": True}, "elementary": out})
    assert cell.startswith("가까운 아름초 약 ") and cell.endswith("(통학구역 미확인)")
    far = schools.locate(schools.get_zone_db(), [pt(128.0, 36.0)], {"elem_line": True})["elementary"]
    assert far["nearest"] is None and school_cell({"plan": {"elem_line": True}, "elementary": far}) == "통학구역 미확인"
    assert any("통학구역을 자료에서 찾지 못했어요" in t for _, t in school_points({"life": {"school": {
        "plan": {"elem_line": True, "elem_facts": True}, "elementary": far}}}))


def test_nearest_differs_from_zone_point(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    # 서쪽 구역 동쪽 끝(경계 바로 안쪽): 가장 가까운 학교는 동쪽 구역의 늘봄초, 통학구역은 아름초
    block = schools.locate(schools.get_zone_db(), [pt(127.0098, 37.5101)], {"elem_line": True, "elem_facts": True})["elementary"]
    assert block["schools"][0]["name"] == "아름초등학교" and block["nearest"]["name"] == "늘봄초등학교"
    texts = [t for _, t in school_points({"life": {"school": {"plan": {"elem_facts": True}, "elementary": block}}})]
    assert any(t.startswith("가장 가까운 학교는 늘봄초(") and "통학구역은 아름초(" in t for t in texts)


def test_middle_zone_and_high_zone(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    out = schools.locate(schools.get_zone_db(), [pt(127.007, 37.511)], {"middle_line": True, "high": True})
    middle = out["middle"]
    assert middle["status"] == "zone" and middle["count"] == 4 and middle["rest"] == 1
    assert [s["name"] for s in middle["schools"]] == ["교문중학교", "구리여자중학교", "인창중학교"]   # 가까운 순
    assert out["high"] == {"status": "equalized", "zone_name": "구리학교군", "count": 2, "general": 1}
    cell = school_cell({"plan": {"middle_line": True}, "middle": middle})
    assert cell.startswith("중학교군 4곳·가장 가까운 교문중 약 ")


def test_single_school_middle_zone_is_not_called_assigned_school(tmp_path):
    zones = [("중학교군:1", "중학교군", "아름중학구", [[square(0.0, 0.0, 1.0, 1.0)]])]
    rows = [{"id": "M", "name": "아름중학교", "level": "중", "lat": 0.5, "lon": 0.5}]
    path = tmp_path / "one.sqlite3"
    make_db(path, zones, rows, [("중학교군:1", "M")])
    block = schools.locate(schools.ZoneDB(path), [pt(0.5, 0.5)], {"middle_line": True})["middle"]
    assert block["count"] == 1
    lines = school_section([{"name": "아름동", "life": {"school": {
        "plan": {"middle_brief": True}, "middle": block, "basis_complex": "아름단지", "zone_data_date": "2026-09-20"}}}])
    assert any("아름중학구(배정 학교 1곳) 아름중학교(공립)" in line for line in lines)
    assert not any("배정 중학교" in line for line in lines)


def test_high_school_non_equalized(tmp_path):
    zones = [("고교비평준화:1", "고교비평준화", "비평준화권", [[square(0.0, 0.0, 1.0, 1.0)]])]
    path = tmp_path / "ne.sqlite3"
    make_db(path, zones, [], [])
    out = schools.locate(schools.ZoneDB(path), [pt(0.5, 0.5)], {"high": True})["high"]
    assert out["status"] == "non_equalized"


def test_zone_lookup_makes_no_network_calls(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)

    async def refuse(*args, **kwargs):
        raise AssertionError("network used")
    monkeypatch.setattr(httpx.AsyncClient, "send", refuse)
    out = asyncio.run(schools.school_summary(schools.get_zone_db(), [pt(127.005, 37.51)],
                                             {"elem_line": True, "elem_facts": True, "middle_brief": True}, "11680", None))
    assert out["elementary"]["status"] == "zone" and out["middle"]["status"] == "zone"


def test_missing_zone_db_disables_school_feature_with_log(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("HOMEFIT_SCHOOL_ZONES_PATH", str(tmp_path / "없음.sqlite3"))
    schools.reset_for_tests()
    with caplog.at_level("WARNING", logger="homefit"):
        assert schools.get_zone_db() is None
        assert schools.get_zone_db() is None
    assert sum("통학구역 자료" in r.message for r in caplog.records) == 1   # 경고는 한 번만


def test_stale_zone_data_warns(tmp_path, monkeypatch, caplog):
    path = standard_db(tmp_path, monkeypatch)
    sqlite3.connect(path).execute("UPDATE meta SET value='2020-03-01' WHERE key='source_date'").connection.commit()
    schools.reset_for_tests()
    with caplog.at_level("WARNING", logger="homefit"):
        assert schools.get_zone_db() is not None
    assert any("개월 전" in r.message for r in caplog.records)
    assert schools.data_age_months("2026-09-20", datetime(2026, 12, 5).date()) == 3


# ---------------------------------------------------------------------------
# 집단·아이 시기별 표시
# ---------------------------------------------------------------------------
def education(cond):
    from homefit.life import education_plan
    return education_plan(cond)


def plan_of(cond):
    return schools.school_plan(cond, education(cond))


def test_single_household_has_no_school_fields(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    cond = HomeConditions(workplaces=[{"query": "강남역"}]).normalized()[0]
    assert cond.household == "1인" and plan_of(cond) == {}

    class Maps:
        async def category(self, *args, **kwargs):
            raise AssertionError("1인가구는 교육 시설을 조회하지 않는다")
    called = []
    monkeypatch.setattr(schools, "get_zone_db", lambda: called.append(1))
    life = asyncio.run(collect_life(ResolvedLocation(name="동", longitude=127.005, latitude=37.51, resolution="t"),
                                    {"sido": "서울", "sigungu": "가구", "code": "11680"}, cond, SingleMaps(), NoPublic()))
    assert "school" not in life and not called and "elementary" not in life


class SingleMaps:
    def __init__(self):
        self.codes = []

    async def category(self, center, code, radius, query=None):
        self.codes.append(code)
        return {"status": "verified", "count": 0, "radius_m": radius, "places": []}


class NoPublic:
    async def stores(self, *args):
        return {"items": [], "complete": True, "retrieved_at": "x"}

    async def hospitals(self, *args):
        return {"items": [], "complete": True, "retrieved_at": "x"}


def test_newlywed_without_kids_gets_one_line_only():
    cond = HomeConditions(workplaces=[{"query": "강남역"}], household="신혼").normalized()[0]
    assert plan_of(cond) == {"elem_line": True}
    assert not schools.has_section(plan_of(cond))


def test_newlywed_with_stage_same_as_family():
    newly = HomeConditions(workplaces=[{"query": "강남역"}], household="신혼", family={"stage": "초등"}).normalized()[0]
    fam = HomeConditions(workplaces=[{"query": "강남역"}], household="가족", family={"stage": "초등"}).normalized()[0]
    assert plan_of(newly) == plan_of(fam)
    kids_only = HomeConditions(workplaces=[{"query": "강남역"}], household="신혼", family={"kids": "예정"}).normalized()[0]
    assert plan_of(kids_only) == plan_of(family())   # 시기 모름 = 가족(시기 모름)과 같다


def test_stage_matrix():
    assert plan_of(family("영유아")) == {"elem_line": True, "elem_facts": True, "care": True}
    assert plan_of(family("초등")) == {"elem_line": True, "elem_facts": True, "care": True, "middle_brief": True}
    assert plan_of(family("중고등")) == {"middle_line": True, "middle_facts": True, "grad": True, "high": True}
    assert plan_of(family()) == {"elem_line": True, "elem_facts": True, "middle_brief": True}   # 돌봄교실 없음


def test_graduate_destinations_only_for_middle_stage_or_priority():
    assert "grad" not in plan_of(family("초등"))
    assert plan_of(family("초등", school_focus=True))["grad"] is True
    assert plan_of(family("중고등"))["grad"] is True
    assert "grad" not in plan_of(HomeConditions(workplaces=[{"query": "강남역"}], household="신혼").normalized()[0])
    assert HomeConditions(workplaces=[{"query": "강남역"}], school_focus="예").school_focus is True
    assert HomeConditions(workplaces=[{"query": "강남역"}], school_focus="모르겠음").school_focus is None


# ---------------------------------------------------------------------------
# 학교알리미 값
# ---------------------------------------------------------------------------
REAL_ELEMENTARY = {"SCHUL_CODE": "S010000737", "SCHUL_NM": "서울개원초등학교", "COL_S_SUM": 1006, "COL_C_SUM": 44, "COL_SUM": 22.9}
REAL_CARE = {"SCHUL_CODE": "S010000737", "ECC_PM_OPER_CCCLA_FGR": 3, "ECC_PM_PTPT_STDNT_FGR": 70,
             "ECC_DINNR_OPER_CCCLA_FGR": 0, "ECC_DINNR_PTPT_STDNT_FGR": 0}
REAL_MIDDLE = {"SCHUL_CODE": "S010000698", "COL_FGR_SUM": "940(15)", "AVG_FGR_SUM": 30.3, "COL_SUM": "31(3)"}
REAL_BASIC = {"SCHUL_CODE": "S010000698", "SCHUL_NM": "개원중학교", "COEDU_SC_CODE": "남녀공학", "FOND_SC_CODE": "공립",
              "CLOSE_YN": "N", "LTTUD": 37.49, "LGTUD": 127.06, "JU_ORG_NM": "서울특별시강남서초교육지원청"}


def test_facts_are_read_from_the_columns_checked_against_real_responses():
    assert elementary_payload(REAL_ELEMENTARY) == {"students": 1006, "classes": 44, "per_class": 22.9}
    assert care_payload(REAL_CARE)["care"]["pm"] == {"rooms": 3, "students": 70}
    assert middle_payload(REAL_MIDDLE) == {"students": 940, "classes": 31, "per_class": 30.3}
    merged = merge_rows("중", {"0": [REAL_BASIC], "62": [REAL_MIDDLE]})
    assert merged["S010000698"]["coedu"] == "남녀공학" and merged["S010000698"]["students"] == 940


def test_graduate_columns_are_off_until_their_meaning_is_known():
    assert graduate_payload({"COL_S": 67, "COL_4": 31}) == {}
    spec = {"api_type": "22", "total": "COL_S", "groups": [("일반고", ["COL_4"]), ("특성화고", ["COL_3"])]}
    assert graduate_payload({"COL_S": 67, "COL_4": 31, "COL_3": 11}, spec)["graduates"] == {
        "total": 67, "groups": [["일반고", 31], ["특성화고", 11]]}
    assert graduate_payload({"COL_S": 10, "COL_4": 31, "COL_3": 11}, spec) == {}   # 합이 졸업생 수를 넘으면 열 뜻이 틀린 것


def facts_cache(tmp_path, codes_to_payload, level="초", region="11000"):
    cache = PublicCache(tmp_path / "public.sqlite3")
    cache.facts_put(level, 2026, {c: {**p, "year": 2026} for c, p in codes_to_payload.items()}, "warm")
    cache.facts_mark(region, level, 2026, "warm")
    return cache


def run_summary(plan, points, info, region="11000"):
    return asyncio.run(schools.school_summary(schools.get_zone_db(), points, plan, region, info))


def test_without_schoolinfo_key_shows_zones_only(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    info = SchoolInfo("", PublicCache(tmp_path / "p.sqlite3"))
    out = run_summary({"elem_line": True, "elem_facts": True, "care": True}, [pt(127.005, 37.51)], info)
    assert info.calls == 0 and out["elementary"]["facts_state"] == "none"
    lines = school_section([{"name": "아름동", "life": {"school": out}}])
    assert "학교알리미" not in lines[1] and "통학구역 자료 2026.09 기준" in lines[1]
    assert not any("학생 수는 이번에" in line or "전교생" in line for line in lines)


def test_facts_from_cache_fill_the_section(tmp_path, monkeypatch):
    path = standard_db(tmp_path, monkeypatch)
    cache = facts_cache(tmp_path, {"E1": {**elementary_payload(REAL_ELEMENTARY), **care_payload(REAL_CARE)}})
    out = run_summary({"elem_line": True, "elem_facts": True, "care": True}, [pt(127.005, 37.51, "범지기11단지")],
                      SchoolInfo("", cache))
    lines = school_section([{"name": "세종 아름동", "life": {"school": out}}])
    assert lines[1] == "## 학교 (통학구역 자료 2026.09 · 학교알리미 2026년 공시 기준)"
    text = "\n".join(lines)
    assert "- 세종 아름동 (범지기11단지 기준)" in text
    assert "초등학교: 아름초등학교, 걸어서 약 " in text and "전교생 1,006명, 학급당 22.9명." in text
    assert "돌봄교실: 오후 3실(참여 70명)." in text
    assert path.exists()


def test_school_link_is_used_for_facts(tmp_path, monkeypatch):
    path = standard_db(tmp_path, monkeypatch)
    sqlite3.connect(path).execute("INSERT INTO school_link VALUES ('E1', 'S010000737', 'name')").connection.commit()
    schools.reset_for_tests()
    cache = facts_cache(tmp_path, {"S010000737": elementary_payload(REAL_ELEMENTARY)})
    out = run_summary({"elem_line": True, "elem_facts": True}, [pt(127.005, 37.51)], SchoolInfo("", cache))
    assert out["elementary"]["schools"][0]["facts"]["students"] == 1006


def mock_info(tmp_path, handler, key="K"):
    return SchoolInfo(key, PublicCache(tmp_path / "lazy.sqlite3"), transport=httpx.MockTransport(handler), year=2026)


def test_missing_region_is_fetched_once_then_read_from_cache(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    seen = []

    def handler(request):
        params = request.url.params
        seen.append((params["apiType"], params["pbanYr"], params["sggCode"], params["sidoCode"], params["schulKndCode"]))
        rows = {"0": [{"SCHUL_CODE": "E1", "SCHUL_NM": "아름초등학교", "CLOSE_YN": "N"}],
                "09": [{**REAL_ELEMENTARY, "SCHUL_CODE": "E1"}], "59": [{**REAL_CARE, "SCHUL_CODE": "E1"}]}[params["apiType"]]
        return httpx.Response(200, json={"resultCode": "success", "resultMsg": "성공", "list": rows})
    info = mock_info(tmp_path, handler)
    out = run_summary({"elem_line": True, "elem_facts": True, "care": True}, [pt(127.005, 37.51)], info, "11680")
    assert out["elementary"]["schools"][0]["facts"]["students"] == 1006 and len(seen) == 3
    assert {s[2] for s in seen} == {"11680"} and {s[3] for s in seen} == {"11"} and {s[4] for s in seen} == {"02"}
    again = run_summary({"elem_line": True, "elem_facts": True}, [pt(127.005, 37.51)], info, "11680")
    assert again["elementary"]["schools"][0]["facts"]["students"] == 1006 and len(seen) == 3   # 더 부르지 않는다


def test_unpublished_year_falls_back_to_last_year_and_says_so(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)

    def handler(request):
        if request.url.params["pbanYr"] == "2026" and request.url.params["apiType"] != "0":
            return httpx.Response(200, json={"resultCode": "fail", "resultMsg": "선택하신 항목은 해당 연도에 공시되지 않은 항목으로 제공이 불가합니다."})
        rows = [{"SCHUL_CODE": "E1", "SCHUL_NM": "아름초등학교", **REAL_ELEMENTARY, "SCHUL_CODE_": 1}]
        rows[0]["SCHUL_CODE"] = "E1"
        return httpx.Response(200, json={"resultCode": "success", "resultMsg": "성공", "list": rows})
    out = run_summary({"elem_line": True, "elem_facts": True}, [pt(127.005, 37.51)], mock_info(tmp_path, handler), "11680")
    facts = out["elementary"]["schools"][0]["facts"]
    assert facts["year"] == 2025
    lines = school_section([{"name": "아름동", "life": {"school": {**out, "elementary": {
        **out["elementary"], "schools": [{**out["elementary"]["schools"][0], "facts": {**facts, "year": 2025}}]}}}}])
    assert any("(2025년 공시)" in line for line in lines) or "학교알리미 2025년 공시" in lines[1]


def test_schoolinfo_fetch_failure_keeps_report(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)

    def handler(request):
        return httpx.Response(200, json={"resultCode": "fail", "resultMsg": "인증키가 유효하지 않습니다."})
    out = run_summary({"elem_line": True, "elem_facts": True}, [pt(127.005, 37.51)], mock_info(tmp_path, handler), "11680")
    assert out["elementary"]["status"] == "zone" and out["elementary"]["facts_state"] == "failed"
    text = "\n".join(school_section([{"name": "아름동", "life": {"school": out}}]))
    assert "아름초등학교" in text and "학생 수는 이번에 확인하지 못했어요" in text


# ---------------------------------------------------------------------------
# 문구
# ---------------------------------------------------------------------------
def elem_item(per_class=29.1, students=1012, **extra):
    block = {"status": "zone", "zone_name": "아름", "joint": False, "varies": [], "nearest": None,
             "schools": [{"id": "E1", "name": "아름초등학교", "distance_m": 140, "walk_min": 2, "founding": "공립",
                          "facts": {"students": students, "per_class": per_class, "classes": 40, "year": 2026}}], **extra}
    return {"name": "세종 아름동", "life": {"school": {"plan": {"elem_line": True, "elem_facts": True}, "elementary": block,
                                                   "basis_complex": "범지기마을", "zone_data_date": "2026-09-20"}}}


def test_overcrowded_point_at_28():
    texts = lambda v: [t for _, t in school_points(elem_item(per_class=v))]
    assert any("과밀학급 기준(28명)을 넘어요" in t for t in texts(28.0))
    assert any("학급당 29.1명으로" in t for t in texts(29.1))
    assert not any("과밀" in t for t in texts(27.9))


def test_small_school_point_at_60():
    texts = lambda n: [t for _, t in school_points(elem_item(students=n))]
    assert any("전교생이 60명인 작은 학교예요" in t for t in texts(60))
    assert not any("작은 학교" in t for t in texts(61))


def test_far_walk_point_at_15_minutes():
    item = elem_item()
    item["life"]["school"]["elementary"]["schools"][0]["walk_min"] = 15
    assert any("걸어서 약 15분이에요" in t and "통학 버스" in t for _, t in school_points(item))


def test_school_section_header_has_dates_and_range_mark():
    lines = school_section([elem_item()])
    assert lines[1] == "## 학교 (통학구역 자료 2026.09 · 학교알리미 2026년 공시 기준)"
    assert "schoolzone.emac.kr" in lines[2]
    assert not any("~" in line for line in lines)


def test_graduate_destinations_are_counts_not_ratios_and_carry_the_notice():
    middle = {"status": "zone", "zone_name": "구리 제1학교군", "count": 6, "rest": 3, "schools": [
        {"id": "M1", "name": "교문중학교", "distance_m": 400, "walk_min": 6, "founding": "공립", "facts": {
            "students": 742, "per_class": 27.5, "year": 2026, "coedu": "남녀공학",
            "graduates": {"total": 251, "groups": [["일반고", 221], ["특성화고", 14], ["자사고", 4]]}}},
        {"id": "M2", "name": "구리여자중학교", "distance_m": 700, "walk_min": 10, "founding": "공립",
         "facts": {"students": 500, "per_class": 25.0, "year": 2026, "coedu": "여"}}]}
    item = {"name": "구리시 교문동", "life": {"school": {"plan": {"middle_line": True, "middle_facts": True, "grad": True},
                                                     "middle": middle, "basis_complex": "한성", "zone_data_date": "2026-09-20"}}}
    text = "\n".join(school_section([item]))
    assert "교문중학교 졸업생 251명의 진학(2026년 공시): 일반고 221명, 특성화고 14명, 자사고 4명, 그 밖 12명." in text
    assert text.count("학교의 교육 수준을 뜻하지 않아요") == 1
    assert "구리 제1학교군 6곳 가운데 배정돼요" in text and "그 밖 3곳" in text
    assert "%" not in text
    assert any("가까운 중학교 2곳 가운데 남녀공학은 1곳이에요" in t for _, t in school_points(item))
    no_grad = {**item, "life": {"school": {**item["life"]["school"], "plan": {"middle_line": True, "middle_facts": True}}}}
    assert "졸업생" not in "\n".join(school_section([no_grad]))


def test_no_ratio_or_rank_words_anywhere_in_school_text():
    text = "\n".join(school_section([elem_item(per_class=29.1)])) + "\n" + "\n".join(t for _, t in school_points(elem_item(29.1)))
    for word in ("순위", "명문", "우수", "좋은 학군", "등급", "점수", "%"):
        assert word not in text


# ---------------------------------------------------------------------------
# 전체 파이프라인
# ---------------------------------------------------------------------------
class FakeMaps:
    def __init__(self):
        self.calls, self.regions, self.codes = 0, {}, []

    async def resolve(self, location):
        self.calls += 1
        return ResolvedLocation(name=location.name, longitude=127.005, latitude=37.5101, resolution="합성 테스트 좌표")

    async def region(self, point):
        self.calls += 1
        index = self.regions.setdefault(point.name, len(self.regions))
        return {"code": f"11{index:03d}", "name": f"서울특별시 {point.name.split()[-1]}", "sido": "서울특별시",
                "sigungu": point.name.split()[-1]}

    async def category(self, center, code, radius, query=None):
        self.calls += 1
        self.codes.append(code)
        return {"status": "verified", "count": 0, "radius_m": radius, "places": []}


class FakeRoutes:
    calls = elements = 0

    async def matrix(self, origins, destinations, arrivals, mode="arrival"):
        self.calls += 1
        self.elements += len(origins) * len(destinations)
        return [[{"minutes": 30, "duration_seconds": 1800, "arrival_time": arrivals[i]} for i in range(len(destinations))]
                for _ in origins]


class FakePublic:
    calls = cache_hits = 0

    async def rents(self, kind, code, month):
        rows = [{"aptNm": f"단지{n}", "offiNm": "x", "mhouseNm": "x", "deposit": "30000", "monthlyRent": "0",
                 "excluUseAr": "59", "contractType": "신규", "umdNm": "가동", "jibun": "1", "floor": str(n + 3),
                 "buildYear": "2012"} for n in range(5)]
        return {"items": rows if month == "202611" else [], "complete": True, "retrieved_at": NOW.isoformat()}

    async def stores(self, *args):
        return {"items": [], "complete": True, "retrieved_at": NOW.isoformat()}

    async def hospitals(self, *args):
        return {"items": [], "complete": True, "retrieved_at": NOW.isoformat()}


def run_search(cond, info=None, maps=None):
    maps = maps or FakeMaps()
    extra = {"schoolinfo": info} if info is not None else {}
    return asyncio.run(search(cond, maps, FakeRoutes(), FakePublic(), now=NOW, **extra)), maps


def conditions(**extra):
    return HomeConditions(workplaces=[{"query": "강남역"}], region_queries=["서울 가구"], area_m2=[59], **extra)


def test_family_report_uses_zone_school_instead_of_kakao_search(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    cache = facts_cache(tmp_path, {"E1": {**elementary_payload(REAL_ELEMENTARY), **care_payload(REAL_CARE)}}, region="11000")
    result, maps = run_search(conditions(household="가족", family={"stage": "초등"}), SchoolInfo("", cache))
    assert result["results"] and "SC4" not in maps.codes
    report = result["report_markdown"]
    assert "통학구역 아름초 약 " in report and "## 학교 (통학구역 자료 2026.09 · 학교알리미 2026년 공시 기준)" in report
    assert "중학교: 구리 제1학교군 4곳 가운데 배정돼요" in report
    assert report.index("## 학교") > report.index("## 동네별 시세 예시와 매물 확인") < report.index("## 동네 둘러볼 때 확인할 점")
    assert report.index("## 학교") < report.index("## 동네 둘러볼 때 확인할 점")
    assert "학교까지 걷는 시간은 직선거리 어림값이라" not in report   # 절 머리로 올라갔다
    assert "한국교육시설안전원 학구도(2026.09 기준)" in report and "학교알리미(한국교육학술정보원) 2026년 공시" in report
    assert "학교알리미(한국교육학술정보원)" in result["attribution"]
    life = result["results"][0]["life"]
    assert "school" in life and "elementary" not in life and "_complex_points" not in result["results"][0]


def test_newlywed_report_has_one_line_and_no_school_section(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    result, maps = run_search(conditions(household="신혼"))
    report = result["report_markdown"]
    assert "통학구역 아름초 약 " in report and "## 학교" not in report and "SC4" not in maps.codes
    assert "아이 계획이나 아이 시기를 적으면 통학구역 학교의 학생 수와 중학교군도 보여 드려요." in report


def test_single_report_has_no_school_words(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    result, maps = run_search(conditions())
    report = result["report_markdown"]
    assert result["conditions"]["household"] == "1인"
    assert "통학구역" not in report and "학교" not in report.replace("학교알리미", "") and "SC4" not in maps.codes
    assert "school" not in result["results"][0]["life"] and "학교알리미" not in result["attribution"]


def test_school_values_do_not_change_ranking(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    plain, _ = run_search(conditions(household="가족", family={"stage": "초등"}))
    crowded = facts_cache(tmp_path, {"E1": {"students": 30, "per_class": 40.0, "classes": 1}}, region="11000")
    other, _ = run_search(conditions(household="가족", family={"stage": "초등"}), SchoolInfo("", crowded))
    assert [r["name"] for r in plain["results"]] == [r["name"] for r in other["results"]]
    assert [r["fits"] for r in plain["results"]] == [r["fits"] for r in other["results"]]
    assert [r["rank"] for r in plain["results"]] == [r["rank"] for r in other["results"]]
    assert "과밀학급" in other["report_markdown"] and "과밀학급" not in plain["report_markdown"]


def test_without_zone_data_runs_exactly_as_before(tmp_path, monkeypatch):
    monkeypatch.setenv("HOMEFIT_SCHOOL_ZONES_PATH", str(tmp_path / "없음.sqlite3"))
    schools.reset_for_tests()
    result, maps = run_search(conditions(household="가족", family={"stage": "초등"}))
    assert "SC4" in maps.codes and "elementary" in result["results"][0]["life"]
    assert "school" not in result["results"][0]["life"] and "## 학교" not in result["report_markdown"]
    assert "학구도" not in result["attribution"] and "학교알리미" not in result["report_markdown"]
    assert result["rules_version"] == 4


def test_server_info_reports_school_state(tmp_path, monkeypatch):
    from homefit import server
    monkeypatch.setenv("HOMEFIT_SCHOOL_ZONES_PATH", str(tmp_path / "없음.sqlite3"))
    schools.reset_for_tests()
    monkeypatch.delenv("SCHOOLINFO_API_KEY", raising=False)
    info = server.get_server_info()
    assert info["version"] == "0.5.1" and info["keys_configured"]["schoolinfo"] is False
    assert info["school_zones"]["loaded"] is False
    standard_db(tmp_path, monkeypatch)
    monkeypatch.setenv("SCHOOLINFO_API_KEY", "x")
    info = server.get_server_info()
    assert info["keys_configured"]["schoolinfo"] is True and info["school_zones"]["loaded"] is True
    assert info["school_zones"]["source_date"] == "2026-09-20"


def test_check_points_include_school_points_under_the_child_topic():
    item = elem_item(per_class=29.1)
    cond = {"household": "가족", "workplaces": [], "arrival_date": "2026-12-07"}
    points = check_points({**item, "price": {}, "complexes": []}, cond, limit=8)
    assert any("과밀학급" in p for p in points)
    assert life_text({"school": item["life"]["school"]}).startswith("통학구역 아름초 약 2분")


# ---------------------------------------------------------------------------
# 가공 도구: 합성 SHP·CSV
# ---------------------------------------------------------------------------
PRJ_5186 = ('PROJCS["Korean_1985_Korea_Central_Belt_GRS80",GEOGCS["GCS_GRS_1980",DATUM["D_GRS_1980",'
            'SPHEROID["GRS_1980",6378137.0,298.257222101]],PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]],'
            'PROJECTION["Transverse_Mercator"],PARAMETER["False_Easting",200000.0],PARAMETER["False_Northing",600000.0],'
            'PARAMETER["Central_Meridian",127.0],PARAMETER["Scale_Factor",1.0],PARAMETER["Latitude_Of_Origin",38.0],UNIT["Meter",1.0]]')
CX, CY = 200000.0, 600000.0   # 중부원점 GRS80의 기준점 = 경도 127, 위도 38


def clockwise(x0, y0, x1, y1):
    return [(x0, y0), (x0, y1), (x1, y1), (x1, y0), (x0, y0)]


def make_shp(records):
    """records: 레코드마다 고리 목록. 단순 Polygon(5) SHP 바이트."""
    body = b""
    for number, rings in enumerate(records, 1):
        points = [p for ring in rings for p in ring]
        starts, total = [], 0
        for ring in rings:
            starts.append(total)
            total += len(ring)
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        content = struct.pack("<i4d2i", 5, min(xs), min(ys), max(xs), max(ys), len(rings), len(points))
        content += struct.pack(f"<{len(starts)}i", *starts)
        content += b"".join(struct.pack("<dd", *p) for p in points)
        body += struct.pack(">2i", number, len(content) // 2) + content
    header = struct.pack(">i5ii", 9994, 0, 0, 0, 0, 0, (100 + len(body)) // 2) + struct.pack("<ii8d", 1000, 5, 0, 0, 0, 0, 0, 0, 0, 0)
    return header + body


def make_dbf(columns, rows, encoding="cp949"):
    fields = b"".join(name.encode(encoding).ljust(11, b"\x00") + b"C" + b"\x00" * 4 + bytes([size]) + b"\x00" * 15
                      for name, size in columns)
    record_len = 1 + sum(size for _, size in columns)
    header = struct.pack("<4BIHH", 3, 26, 1, 1, len(rows), 32 + len(fields) + 1, record_len) + b"\x00" * 20
    data = b"".join(b" " + b"".join(str(row[i]).encode(encoding).ljust(size)[:size] for i, (_, size) in enumerate(columns))
                    for row in rows)
    return header + fields + b"\x0d" + data + b"\x1a"


def write_zip(path, **members):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in members.items():
            archive.writestr(name.replace("_", "."), data)


def lonlat(x, y):
    return geo.projection_from_prj(PRJ_5186).to_wgs84(x, y)


def write_raw(raw: Path, *, with_prj=True, drop_east=False):
    raw.mkdir(parents=True, exist_ok=True)
    elementary = [clockwise(CX - 1000, CY - 1000, CX, CY + 1000), clockwise(CX, CY - 1000, CX + 1000, CY + 1000)]
    names = [(("1", "아름초학구", "세종교육청")), ("2", "늘봄초학구", "세종교육청")]
    if drop_east:
        elementary, names = elementary[:1], names[:1]
    cols = [("학구ID", 8), ("학구명", 20), ("교육청", 20)]
    parts = {"x_shp": make_shp([[ring] for ring in elementary]), "x_dbf": make_dbf(cols, names)}
    if with_prj:
        parts["x_prj"] = PRJ_5186
    write_zip(raw / "한국교육시설안전원_초등학교통학구역_20260920.zip", **parts)
    middle = [[clockwise(CX - 1000, CY - 1000, CX + 1000, CY + 1000)]]
    write_zip(raw / "한국교육시설안전원_중학교학교군_20260920.zip", m_shp=make_shp(middle),
              m_dbf=make_dbf(cols, [("11", "세종 제1학교군", "세종교육청")]), m_prj=PRJ_5186)
    rows = [("E1", "아름초등학교", "초등학교", "공립", "운영", CX - 500, CY), ("E2", "늘봄초등학교", "초등학교", "공립", "운영", CX + 500, CY),
            ("E9", "폐교초등학교", "초등학교", "공립", "폐교", CX - 400, CY),
            ("M1", "아름중학교", "중학교", "공립", "운영", CX - 400, CY + 100)]
    lines = ["학교ID,학교명,학교급,설립구분,운영상태,위도,경도,교육청"]
    for sid, name, level, founding, status, x, y in rows:
        lon, lat = lonlat(x, y)
        lines.append(f"{sid},{name},{level},{founding},{status},{lat:.6f},{lon:.6f},세종교육청")
    (raw / "초중등학교위치_20260920.csv").write_bytes("\n".join(lines).encode("cp949"))
    links = ["학구ID,학교ID,학교명,학교급,교육청", "1,E1,아름초등학교,초등학교,세종교육청", "1,E9,폐교초등학교,초등학교,세종교육청",
             "2,E2,늘봄초등학교,초등학교,세종교육청", "11,M1,아름중학교,중학교,세종교육청"]
    (raw / "학교학구도연계정보_20260920.csv").write_bytes("\n".join(links).encode("cp949"))


def build_args(tmp_path, **overrides):
    values = {"epsg": None, "id_field": None, "name_field": None, "source_date": None,
              "cache": str(tmp_path / "none.sqlite3"), "samples": str(tmp_path / "samples.json"),
              "accept_count_change": False, "max_empty_zones": 0, "files": {}}
    values.update(overrides)
    return SimpleNamespace(**values)


def test_build_reads_cp949_and_reprojects(tmp_path):
    raw, out = tmp_path / "raw", tmp_path / "out.sqlite3"
    write_raw(raw)
    meta = builder.build(raw, out, build_args(tmp_path), log=lambda *_: None)
    assert meta["source_date"] == "2026-09-20" and meta["zones"] == 3
    db = schools.ZoneDB(out)
    for zone in db.zones:
        assert 124 < zone["minx"] < zone["maxx"] < 132 and 33 < zone["miny"] < zone["maxy"] < 39
    assert {z["name"] for z in db.zones} >= {"아름초학구", "늘봄초학구", "세종 제1학교군"}   # cp949 한글이 깨지지 않는다
    lon, lat = lonlat(CX - 500, CY)
    here = db.zones_at(lon, lat)
    assert [s["name"] for s in db.zone_schools(here["초등통학구역"]["id"], "초")] == ["아름초등학교"]   # 폐교 학교 제외
    assert len(db.zone_schools(here["중학교군"]["id"], "중")) == 1
    assert db.nearest("초", lon, lat)["name"] == "아름초등학교"


def test_build_without_prj_asks_for_epsg_and_accepts_it(tmp_path):
    raw = tmp_path / "raw"
    write_raw(raw, with_prj=False)
    with pytest.raises(geo.DataError) as error:
        builder.build(raw, tmp_path / "o.sqlite3", build_args(tmp_path), log=lambda *_: None)
    assert "--epsg" in str(error.value) and "5186" in str(error.value)
    # 초등 파일만 .prj가 없다. --epsg로 알려 주면 된다.
    builder.build(raw, tmp_path / "o.sqlite3", build_args(tmp_path, epsg=5186), log=lambda *_: None)


def test_build_stops_when_converted_coordinates_leave_korea(tmp_path):
    raw = tmp_path / "raw"
    write_raw(raw)
    with pytest.raises(geo.DataError) as error:
        builder.build(raw, tmp_path / "o.sqlite3", build_args(tmp_path, epsg=5179), log=lambda *_: None)   # 틀린 좌표계
    assert "한국 범위 밖" in str(error.value)


def test_build_reports_missing_files_in_korean(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    with pytest.raises(geo.DataError) as error:
        builder.build(raw, tmp_path / "o.sqlite3", build_args(tmp_path), log=lambda *_: None)
    assert "초중등학교위치" in str(error.value) and "찾지 못했습니다" in str(error.value)


def test_build_stops_on_unknown_columns_and_lists_them(tmp_path):
    raw = tmp_path / "raw"
    write_raw(raw)
    write_zip(raw / "한국교육시설안전원_중학교학교군_20260920.zip", m_shp=make_shp([[clockwise(CX, CY, CX + 10, CY + 10)]]),
              m_dbf=make_dbf([("가나", 8), ("다라", 8)], [("1", "2")]), m_prj=PRJ_5186)
    with pytest.raises(geo.DataError) as error:
        builder.build(raw, tmp_path / "o.sqlite3", build_args(tmp_path), log=lambda *_: None)
    assert "가나" in str(error.value) and "--id-field" in str(error.value)


def test_build_aborts_on_row_count_drop_and_keeps_old_file(tmp_path):
    raw, out = tmp_path / "raw", tmp_path / "out.sqlite3"
    write_raw(raw)
    builder.build(raw, out, build_args(tmp_path), log=lambda *_: None)
    before = out.read_bytes()
    write_raw(raw, drop_east=True)
    (raw / "학교학구도연계정보_20260920.csv").write_bytes(
        "학구ID,학교ID,학교명,학교급,교육청\n1,E1,아름초등학교,초등학교,세종교육청\n11,M1,아름중학교,중학교,세종교육청\n".encode("cp949"))
    with pytest.raises(builder.BuildError) as error:
        builder.build(raw, out, build_args(tmp_path), log=lambda *_: None)
    assert "±5%" in str(error.value) and out.read_bytes() == before
    builder.build(raw, out, build_args(tmp_path, accept_count_change=True), log=lambda *_: None)   # 알고 받으면 바뀐다


def seed_basics(tmp_path, codes_by_name):
    cache = PublicCache(tmp_path / "basics.sqlite3")
    cache.facts_put("초", 2026, {code: {"name": name, "office": "세종특별자치시교육청", "lat": 36.5, "lon": 127.0}
                                for code, name in codes_by_name.items()}, "warm")
    return tmp_path / "basics.sqlite3"


def test_build_aborts_on_low_link_rate_and_links_when_complete(tmp_path):
    raw, out = tmp_path / "raw", tmp_path / "out.sqlite3"
    write_raw(raw)
    low = seed_basics(tmp_path, {"S1": "아름초등학교"})   # 늘봄초·아름중은 학교알리미에 없다 → 3곳 중 1곳만 이어진다
    with pytest.raises(builder.BuildError) as error:
        builder.build(raw, out, build_args(tmp_path, cache=str(low)), log=lambda *_: None)
    assert "98%" in str(error.value) and not out.exists()
    cache = PublicCache(tmp_path / "full.sqlite3")
    cache.facts_put("초", 2026, {"S1": {"name": "아름초등학교", "office": "세종특별자치시교육청"},
                                "S2": {"name": "늘봄초등학교", "office": "세종특별자치시교육청"}}, "warm")
    cache.facts_put("중", 2026, {"S3": {"name": "아름중학교", "office": "세종특별자치시교육청"}}, "warm")
    builder.build(raw, out, build_args(tmp_path, cache=str(tmp_path / "full.sqlite3")), log=lambda *_: None)
    db = schools.ZoneDB(out)
    assert db.code_of("E1") == "S1" and db.code_of("M1") == "S3"


def test_school_link_by_code_name_near():
    basics = {"S000": {"name": "가나초등학교", "office": "서울특별시강남서초교육지원청", "lat": 37.5, "lon": 127.0},
              "S101": {"name": "서울다라초등학교", "office": "서울특별시강동송파교육지원청", "lat": 37.52, "lon": 127.1},
              "S201": {"name": "마바초등학교", "office": "서울특별시강남서초교육지원청", "lat": 37.50, "lon": 127.00},
              "S202": {"name": "마바초등학교", "office": "서울특별시강남서초교육지원청", "lat": 37.60, "lon": 127.20}}
    zone = [{"id": "S000", "name": "가나초등학교", "level": "초", "office": "서울", "lat": None, "lon": None},   # 같은 코드
            {"id": "Z2", "name": "서울다라 초등학교(분교)", "level": "초", "office": "서울특별시교육청", "lat": None, "lon": None},   # 이름
            {"id": "Z3", "name": "마바초", "level": "초", "office": "서울특별시강남서초교육지원청", "lat": 37.5001, "lon": 127.0002},   # 이름 둘 → 좌표
            {"id": "Z4", "name": "없는초등학교", "level": "초", "office": "", "lat": 37.5, "lon": 127.0}]   # 못 잇는다
    links, failed = schoollink.link_schools(zone, basics)
    assert links["S000"] == ("S000", "code") and links["Z2"] == ("S101", "name") and links["Z3"] == ("S201", "near")
    assert "Z4" not in links and failed == ["없는초등학교(Z4)"]
    assert schoollink.normalize_name("서울 다라 초등학교 (구)") == "서울다라초"


def test_build_samples_are_checked(tmp_path):
    raw = tmp_path / "raw"
    write_raw(raw)
    lon, lat = lonlat(CX - 500, CY)
    samples = tmp_path / "samples.json"
    samples.write_text(json.dumps({"samples": [{"name": "표본", "lon": lon, "lat": lat, "elementary": ["늘봄초등학교"]}]}),
                       encoding="utf-8")
    with pytest.raises(builder.BuildError) as error:
        builder.build(raw, tmp_path / "o.sqlite3", build_args(tmp_path, samples=str(samples)), log=lambda *_: None)
    assert "표본 표본" in str(error.value) and not (tmp_path / "o.sqlite3").exists()


def test_projection_matches_known_points():
    assert geo.projection_from_prj(PRJ_5186).to_wgs84(CX, CY) == pytest.approx((127.0, 38.0), abs=1e-6)
    utmk = geo.projection_from_prj(None, 5179).to_wgs84(953898, 1952050)   # 서울시청 부근
    assert utmk == pytest.approx((126.978, 37.5667), abs=0.002)
    assert geo.simplify_ring(square(0, 0, 0.001, 0.001), 5)[0] == (0, 0)


def test_simplify_keeps_corners_and_drops_flat_points():
    ring = [(127.0, 37.5), (127.0005, 37.5), (127.001, 37.5), (127.001, 37.501), (127.0, 37.501), (127.0, 37.5)]
    out = geo.simplify_ring(ring, 5)
    assert (127.0005, 37.5) not in out and (127.001, 37.5) in out and out[0] == out[-1]


def test_warm_tool_needs_key_and_counts_calls(monkeypatch, tmp_path, capsys):
    import warm_school_facts as warm
    monkeypatch.setenv("HOMEFIT_CACHE_PATH", str(tmp_path / "warm.sqlite3"))
    monkeypatch.delenv("SCHOOLINFO_API_KEY", raising=False)
    monkeypatch.setattr(warm, "load_env", lambda: None)
    args = SimpleNamespace(dry_run=True, sido="서울", levels="초,중", limit=0, refresh=False, year=None)
    assert asyncio.run(warm.run(args)) == 0
    assert "예상 호출" in capsys.readouterr().out
    args.dry_run = False
    assert asyncio.run(warm.run(args)) == 1
    assert "SCHOOLINFO_API_KEY가 없습니다" in capsys.readouterr().out


def test_schoolinfo_error_code_is_reported_not_remembered(tmp_path):
    def handler(request):
        return httpx.Response(200, json={"resultCode": "fail", "resultMsg": "인증키 오류"})
    info = mock_info(tmp_path, handler)
    with pytest.raises(MapError) as error:
        asyncio.run(info.fetch_level("11680", "초"))
    assert error.value.code == "SCHOOLINFO_ERROR"
    assert info.cache.facts_marker("11680", "초") is None


def test_attribution_includes_school_sources_only_when_school_data_was_used(tmp_path, monkeypatch):
    standard_db(tmp_path, monkeypatch)
    used, _ = run_search(conditions(household="가족", family={"stage": "초등"}))
    assert "한국교육시설안전원" in used["attribution"] and "학교알리미" in used["attribution"]
    assert render(used).count("## 학교") == 1
