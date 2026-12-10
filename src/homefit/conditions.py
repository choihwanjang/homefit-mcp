from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Any, Literal

from pydantic import Field, PrivateAttr, ValidationError, computed_field, field_validator, model_validator

from .amenities import ALIASES as AMENITY_ALIASES
from .amenities import AMENITIES, MAX_AMENITIES
from .amenities import REDIRECTS as AMENITY_REDIRECTS
from .models import StrictModel
from .units import span

KST = timezone(timedelta(hours=9))
AREA_SPREAD_M2 = 5.0
# 크기를 말하지 않으면 가구 유형으로 정한다. 크기가 섞이면 동네 시세 평균이 의미가 없어진다.
DEFAULT_AREA = {"1인": [15, 40], "신혼": [54, 64], "가족": [79, 89]}
HOUSEHOLDS = ("1인", "신혼", "가족", "셰어")
ROOM_HOUSEHOLDS = ("1인", "셰어")   # 원룸·투룸 크기를 보는 가구(교육 시설은 확인하지 않는다)
ROOM_AREA = {"원룸": [15, 40], "투룸": [30, 50], "쓰리룸": [45, 70]}   # 방 구성을 말했을 때의 크기
SHARE_DETACHED_MAX_M2 = 40   # 셰어가 이 크기를 넘으면 면적 없는 단독·다가구를 예산 판단에서 뺀다
SHARE_AREA = ((2, [30, 50]), (3, [40, 70]), (4, [50, 85]))   # 셰어: 함께 사는 인원이 이만큼 이상이면 그 크기


def default_area(household: str, occupants: int | None = None, rooms: str | None = None) -> list[int]:
    """크기를 말하지 않았을 때의 전용면적. 방 구성 > 가구·함께 사는 인원 순으로 정한다."""
    if rooms in ROOM_AREA:
        return list(ROOM_AREA[rooms])
    if household == "셰어":
        area = [15, 40]
        for people, size in SHARE_AREA:
            if occupants and occupants >= people:
                area = size
        return list(area)
    return list(DEFAULT_AREA[household])


def area_reason(household: str, occupants: int | None, rooms: str | None, area) -> str:
    """크기를 말하지 않아 서버가 정한 이유 한 문장. 가정 줄과 요약의 기준 줄이 같이 쓴다."""
    size = span(f"{area[0]:g}", f"{area[1]:g}")
    if rooms:
        text = f"{rooms}이라고 하셔서 전용 {size}㎡로 찾았어요"
        if household == "셰어" and rooms == "원룸" and occupants and occupants >= 3:
            text += f". {occupants}명이 살 투룸·쓰리룸도 보려면 말해 주세요."
        return text
    if household == "셰어":
        if occupants:
            kind = "원룸" if area[1] <= 40 else "투룸·쓰리룸"
            return f"같이 살 사람이 {occupants}명이라 {kind} 크기(전용 {size}㎡)로 찾았어요"
        return (f"함께 살 인원을 몰라 원룸 크기(전용 {size}㎡)로 찾았어요. "
                "인원이나 투룸·쓰리룸을 말하면 그 크기로 찾아요")
    return f"{household} 가구 기준으로 전용면적 {size}㎡를 찾았습니다."
HouseType = Literal["아파트", "오피스텔", "연립다세대", "단독다가구"]
HOUSE_TYPES = ("아파트", "오피스텔", "연립다세대", "단독다가구")
ROOM_TYPES = ["오피스텔", "연립다세대", "단독다가구"]  # 원룸·투룸이라고만 하면 이 셋을 본다
# 신혼·가족(셰어·1인이 아닌 가구)이 유형을 말하지 않았을 때. 아파트만 보면 월세·낮은 보증금 예산에서 외곽 동네만 남아(판교역 40분, 월세 3,000/100 →
# 1위 30분대 광주시) 빌라·오피스텔도 넣는다. 단독다가구는 면적 자료가 없어 신혼·가족 예산 판단에 쓸 수 없으므로 뺀다.
FAMILY_TYPES = ["아파트", "오피스텔", "연립다세대"]

PREFERENCE_NOTES = {
    "school_distance": "학교가 가까운 곳을 원하셨지만 학교까지의 거리·실제 통학로는 확인하지 못했어요. 학원 수로 대신 평가하지 않았어요.",
    "safety": "밤길 안전·치안은 확인하지 못했어요. 시설 수나 역 거리로 안전하다고 판단하지 않았어요.",
    "school_quality": "학군·학교 수준은 평가하지 않았어요. 학원 접근성과 학교까지의 거리 중 어느 쪽이 중요한지 알려 주시면 구분해 볼 수 있어요.",
}

SOFT_DAYS = 2  # 주 2회 이하로 가는 곳은 상한을 따로 주지 않으면 탈락시키지 않고 시간만 비교한다.
MAX_PLACES = 4
MAX_PEOPLE = 8

# ---------------------------------------------------------------------------
# 너그럽게 읽기
#
# 조건은 LLM이 만든다. "9:00", "신혼부부", "4억", label: null 같은 작은 차이로 실행이 실패하면
# 사용자는 영어 오류 글만 본다. 뜻이 분명한 값은 고쳐 읽고, 뜻을 바꿔 읽은 것은 가정(assumptions)에 적는다.
# 뜻을 알 수 없는 값만 오류로 남긴다.
# ---------------------------------------------------------------------------
BLANKS = {"", "○", "o", "-", "–", "없음", "모름", "미정", "null", "none", "n/a", "해당없음"}


def is_blank(value) -> bool:
    return value is None or (isinstance(value, str) and value.strip().lower().replace(" ", "") in BLANKS)


def josa(word: str, with_final: str, without_final: str) -> str:
    """받침에 맞는 조사. josa('건국대학교', '은', '는') → '는'. 한글이 아니면 받침 없는 쪽."""
    last = word.rstrip("'\")] ")[-1:] if word else ""
    if "가" <= last <= "힣":
        return with_final if (ord(last) - 0xAC00) % 28 else without_final
    if last.isdigit():
        return with_final if last in "013678" else without_final
    return without_final


def parse_time(value) -> str | None:
    """'9:00'·'9시 30분'·'오후 2시'·'0900'·9 → 'HH:MM'. 읽지 못하면 None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float) and value == int(value):
        value = int(value)
    text = str(value).strip().lower()
    if not text:
        return None
    afternoon = any(word in text for word in ("오후", "저녁", "밤", "pm", "p.m"))
    morning = any(word in text for word in ("오전", "아침", "새벽", "am", "a.m"))
    match = re.search(r"(\d{1,2})\s*[:：시]\s*(\d{1,2})?", text)
    if match:
        hour = int(match[1])
        minute = int(match[2]) if match[2] else (30 if "반" in text else 0)
    else:
        digits = re.findall(r"\d+", text)
        if len(digits) != 1 or len(digits[0]) > 4:
            return None
        hour, minute = (int(digits[0]), 0) if len(digits[0]) <= 2 else (int(digits[0][:-2]), int(digits[0][-2:]))
    if afternoon and hour < 12:
        hour += 12
    if morning and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return f"{hour:02d}:{minute:02d}"


def parse_man(value):
    """만원 단위 금액. 40000·'40000'·'4억'·'4억 5천'·'1,000만원'·'700만' → 정수. 읽지 못하면 받은 값 그대로."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return round(value) if math.isfinite(value) else value
    text = re.sub(r"[\s,]", "", str(value)).replace("원", "")
    if text.lower() in BLANKS:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return round(float(text))
    number = r"(\d+(?:\.\d+)?)"
    match = re.fullmatch(rf"(?:{number}억)?(?:{number}천)?(?:{number}백)?{number}?만?", text)
    if not match or not any(match.groups()):
        return value
    eok, thousand, hundred, rest = (float(group) if group else 0.0 for group in match.groups())
    return round(eok * 10000 + thousand * 1000 + hundred * 100 + rest)


def parse_days(value) -> int | None:
    """'주 3회'·'매일(평일)'·3 → 1~7. 읽지 못하면 None(주 5회로 본다)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        count = round(value) if math.isfinite(value) else None
    else:
        text = str(value).replace(" ", "")
        if text.lower() in BLANKS:
            return None
        digits = re.search(r"\d+", text)
        if digits and "월" in text:
            count = 1  # '월 2회'는 주 1회 이하다
        elif digits:
            count = int(digits[0])
        elif "매일" in text or "평일" in text:
            count = 5
        else:
            count = None
    if count is None or count < 1:
        return None
    return min(count, 7)


def parse_minutes(value) -> int | None:
    """'50분'·'1시간 30분'·50 → 분. '없음'·0·읽지 못한 값은 None(상한을 말하지 않은 것)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        minutes = value if math.isfinite(value) else None
    else:
        text = str(value).replace(" ", "")
        if text.lower() in BLANKS or any(word in text for word in ("없", "무관", "상관")):
            return None
        hours, mins = re.search(r"(\d+(?:\.\d+)?)시간", text), re.search(r"(\d+)분", text)
        if hours or mins:
            minutes = (float(hours[1]) * 60 if hours else 0) + (int(mins[1]) if mins else 0)
            if hours and not mins and "반" in text:
                minutes += 30
        else:
            digits = re.search(r"\d+", text)
            minutes = int(digits[0]) if digits else None
    if minutes is None or minutes <= 0:
        return None
    return round(minutes)


def parse_date(value):
    """date·'2026-12-07'·'2026.12.7'·'2026-12-07T09:00' → date. 읽지 못하면 None."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    match = re.search(r"(\d{4})\D{1,2}(\d{1,2})\D{1,2}(\d{1,2})", str(value))
    if not match:
        return None
    try:
        return date(int(match[1]), int(match[2]), int(match[3]))
    except ValueError:
        return None


COUPLE = re.compile(r"남편|아내|와이프|신랑|신부|배우자|예비|여자친구|남자친구|여친|남친|애인")
SELF_LABELS = {"나", "본인", "저", "내", "제", "우리"}
KOREAN_COUNTS = (("여덟", 8), ("일곱", 7), ("여섯", 6), ("다섯", 5), ("넷", 4), ("셋", 3), ("둘", 2), ("혼자", 1), ("한명", 1), ("두명", 2), ("세명", 3), ("네명", 4))


def occupants_alias(value) -> int | None:
    """'3명'·'3인'·'셋'·'혼자'·3 → 정수. 읽지 못하면 None, 8을 넘으면 8."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        count = round(value) if math.isfinite(value) else None
    else:
        text = str(value).replace(" ", "")
        digits = re.search(r"\d+", text)
        count = int(digits[0]) if digits else next((n for word, n in KOREAN_COUNTS if word in text), None)
    if count is None or count < 1:
        return None
    return min(count, 8)


NAME_SPLIT = re.compile(r"[·,/+&]")
KIND_WORDS = re.compile(r"(직장|학교|기타)\d*")
COLLECTIVE = re.compile(r"모두|전부|전원|다\s*같이")


def name_parts(label) -> list[str]:
    """호칭 한 칸에 적힌 서로 다른 이름(적은 그대로). 직장·학교·기타 같은 종류 말은 이름이 아니다."""
    found: list[str] = []
    for part in NAME_SPLIT.split(str(label or "")):
        name = part.strip()
        collective = COLLECTIVE.search(name) or (name.replace(" ", "").endswith("다") and occupants_alias(name))
        if name and not KIND_WORDS.fullmatch(name) and not collective and name not in found:
            found.append(name)
    return found


def label_names(label) -> list[str]:
    """name_parts에서 나·본인 같은 말을 '나' 하나로 센 이름 목록."""
    found: list[str] = []
    for name in name_parts(label):
        name = "나" if name in SELF_LABELS else name
        if name not in found:
            found.append(name)
    return found


def read_people(data: dict, notes: list[str], occupants: int | None = None, group_names: int = 0) -> dict:
    """한 곳에 함께 가는 사람 수(people)와 여러 이름이 적힌 호칭을 읽어 고친다.
    숫자·'3명'·'셋 다'는 그 수, '모두'·'전부'는 함께 살 인원(없으면 호칭에 나온 사람 수, 최소 2명)이다.
    이름이 둘 이상 적힌 호칭은 '나+상욱+환'으로 맞추고 그 수만큼으로 본다. 함께 살 인원보다 많으면 그 수로 줄인다.
    group_names는 모든 곳의 호칭에 나온 서로 다른 사람 수다."""
    out = dict(data)
    raw_label = out.get("label")
    label = "" if is_blank(raw_label) else str(raw_label).strip()
    parts = name_parts(label)
    names = len(parts)
    count = None
    given = out.get("people")
    if isinstance(given, (list, tuple)):
        listed = name_parts("+".join(str(v) for v in given if not is_blank(v)))
        count = len(listed) or None
        if listed and (not label or not parts):
            parts, names = listed, len(listed)
            label = "+".join(listed)
    elif "people" in out and not is_blank(given):
        text = "" if isinstance(given, bool) else given if isinstance(given, (int, float)) else str(given)
        count = None if text == "" else occupants_alias(text)
        if count is None and isinstance(text, str) and COLLECTIVE.search(text):
            count = occupants or max(2, group_names, names)
        if count is None:
            notes.append(f"함께 가는 인원 '{str(given)[:20]}'{josa(str(given)[:20], '을', '를')} 읽지 못해 1명으로 봤어요.")
    if names >= 2:
        label = "+".join(parts)
        count = max(count or 0, names)
    elif label and (COLLECTIVE.search(label) or (label.replace(" ", "").endswith("다") and occupants_alias(label))):
        count = count or occupants or occupants_alias(label) or max(2, group_names)
        label = ""   # 모두·전부는 이름이 아니다
    if count is not None and occupants and count > occupants:
        notes.append(f"함께 가는 인원 {count}명이 함께 살 인원 {occupants}명보다 많아 {occupants}명으로 봤어요.")
        count = occupants
    if count is not None:
        count = min(count, MAX_PEOPLE)
    if "label" in out or label:
        out["label"] = label
    if "people" in out or count is not None:
        out["people"] = count
    return out


def rooms_alias(value) -> str | None:
    """'원룸'·'1.5룸'·'방2'·'쓰리룸' → 원룸·투룸·쓰리룸. 읽지 못하면 None."""
    if is_blank(value):
        return None
    text = str(value).replace(" ", "").lower()
    if text in ROOM_AREA:
        return text
    if re.search(r"쓰리룸|스리룸|포룸|방3|3룸|방4|4룸|three", text):
        return "쓰리룸"
    if re.search(r"투룸|방2|2룸|two", text):
        return "투룸"
    if re.search(r"원룸|1룸|1\.5룸|방1|one", text):
        return "원룸"
    return None


def household_alias(value) -> str | None:
    """'신혼부부'·'예비부부' → 신혼, '1인가구'·'자취' → 1인, '자녀 있는 가족' → 가족. 모르면 None(서버가 추정)."""
    if is_blank(value):
        return None
    text = str(value).replace(" ", "")
    if text in HOUSEHOLDS:
        return text
    no_kids = re.search(r"(자녀|아이|애)[가는도]?없", text)
    if not no_kids and any(word in text for word in ("가족", "자녀", "아이", "육아", "학부모")):
        return "가족"
    couple = COUPLE.search(text)
    if not couple and re.search(r"룸메|친구|셰어|쉐어|하우스메이트|동거|같이사", text):
        return "셰어"
    if couple or any(word in text for word in ("신혼", "예비", "부부", "맞벌이", "커플", "2인", "두명", "둘")):
        return "신혼"
    if any(word in text for word in ("1인", "혼자", "자취", "싱글", "학생", "독신", "한명", "single")):
        return "1인"
    return None


def kind_alias(value) -> str:
    text = str(value).replace(" ", "").lower()
    if text in ("직장", "학교", "기타"):
        return text
    if any(word in text for word in ("학교", "대학", "학원", "캠퍼스", "유치원", "어린이집", "school")):
        return "학교"
    if any(word in text for word in ("직장", "회사", "알바", "아르바이트", "인턴", "근무", "사무실", "출근", "일터",
                                     "work", "office")):
        return "직장"
    return "기타"


def stage_alias(value) -> str | None:
    if is_blank(value):
        return None
    text = str(value).replace(" ", "")
    if any(word in text for word in ("영유아", "영아", "유아", "아기", "어린이집", "유치원", "미취학")):
        return "영유아"
    if "초" in text:
        return "초등"
    if any(word in text for word in ("중", "고", "청소년")):
        return "중고등"
    return None


def house_type_aliases(value, notes: list[str]):
    """'빌라'·'원룸'·['아파트', '아파트'] → 서버가 아는 유형 목록(중복 없음). 모르는 말은 빼고 가정에 적는다."""
    if is_blank(value):
        return None
    raw = re.split(r"[,/·+]|\s+", value) if isinstance(value, str) else value
    if not isinstance(raw, (list, tuple)):
        return value
    found, unknown = [], []
    for item in raw:
        text = str(item).replace(" ", "")
        if not text or text.lower() in BLANKS:
            continue
        if text in HOUSE_TYPES:
            picked = [text]
        elif "아파트" in text:
            picked = ["아파트"]
        elif "오피스텔" in text:
            picked = ["오피스텔"]
        elif any(word in text for word in ("빌라", "연립", "다세대")):
            picked = ["연립다세대"]
        elif any(word in text for word in ("단독", "다가구", "주택")):
            picked = ["단독다가구"]
        elif any(word in text for word in ("원룸", "투룸", "쓰리룸", "자취방", "방")):
            picked = ROOM_TYPES
        else:
            unknown.append(str(item))
            continue
        found += [kind for kind in picked if kind not in found]
    if unknown:
        notes.append(f"주택 유형 {', '.join(repr(u) for u in unknown)}{josa(unknown[-1], '은', '는')} "
                     "알 수 없는 유형이라 뺐어요.")
    return found or None


def priority_alias(value) -> str:
    """'' → both, '서로 비슷하게' → fair, '남편 쪽 가깝게'·'favor: 남편' → favor:남편."""
    if is_blank(value):
        return "both"
    text = str(value).strip()
    lowered = text.lower().replace(" ", "")
    if lowered in ("both", "all") or "모두" in lowered or "상한" in lowered:
        return "both"
    if lowered in ("fair", "balance", "balanced") or any(word in lowered for word in ("비슷", "공평", "균형")):
        return "fair"
    match = re.match(r"\s*favor\s*[:：]\s*(.*)", text, flags=re.IGNORECASE)
    target = match[1] if match else re.sub(r"\s*(쪽|쪽이|쪽을|을|를)?\s*(더\s*)?(가깝게|가까이|우선|먼저|위주).*$", "", text)
    target = target.strip().strip("<>'\"")
    return f"favor:{target}" if target else "both"


def usable_places(value) -> list:
    """장소 이름이 빈 칸인 항목을 뺀 자주 가는 곳 목록. 양식의 '자주 가는 곳 2'를 비워 둔 경우다."""
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [place for place in value
            if not (place is None or (isinstance(place, dict) and is_blank(place.get("query"))))]


LEAVE_ALIASES = ("끝나는시각", "끝나는시간", "퇴근시각", "퇴근시간", "하교시각", "하교시간", "leave_by", "leave_at", "end_time")


def clean_place(data: dict, notes: list[str]) -> dict:
    if "leave_time" not in data:  # 양식의 '끝나는 시각'을 읽은 모델이 다른 이름으로 보낸 경우
        for key in list(data):
            if str(key).replace(" ", "").lower() in LEAVE_ALIASES:
                data = {**data, "leave_time": data[key]}
                break
    data = {key: value for key, value in data.items() if key in HomeWorkplace.model_fields}
    if isinstance(data.get("query"), str):
        data["query"] = " ".join(data["query"].split())
    if "label" in data or "people" in data:
        data = read_people(data, notes)
        if "label" in data:
            data["label"] = data["label"][:30]
            if data["label"].replace(" ", "") == str(data.get("query") or "").replace(" ", ""):
                data["label"] = ""   # 장소 이름을 호칭으로 또 적은 것: 자동 이름표가 붙는다
    if "kind" in data:
        if is_blank(data["kind"]):
            del data["kind"]
        else:
            data["kind"] = kind_alias(data["kind"])
    if "days_per_week" in data:
        data["days_per_week"] = parse_days(data["days_per_week"])
    if "arrive_by" in data:
        given = data["arrive_by"]
        data["arrive_by"] = None if is_blank(given) else parse_time(given)
        if data["arrive_by"] is None and not is_blank(given):
            notes.append(f"도착 시각 '{given}'{josa(str(given), '을', '를')} 읽지 못했어요.")
    if "leave_time" in data:
        given = data["leave_time"]
        data["leave_time"] = None if is_blank(given) else parse_time(given)
        if data["leave_time"] is None and not is_blank(given):
            notes.append(f"끝나는 시각 '{given}'{josa(str(given), '을', '를')} 읽지 못했어요.")
    if "max_min" in data:
        given = data["max_min"]
        minutes = parse_minutes(given)
        if minutes is None and isinstance(given, str) and not is_blank(given) and not re.search(r"없|무관|상관", given):
            notes.append(f"최대 통근 '{given}'{josa(given, '을', '를')} 읽지 못했어요.")
        if minutes is not None and not 5 <= minutes <= 180:
            bounded = max(5, min(180, minutes))
            notes.append(f"최대 통근 {minutes}분은 {bounded}분으로 봤어요(5∼180분만 받아요).")
            minutes = bounded
        data["max_min"] = minutes
    return data


def clean_conditions(data: dict, notes: list[str]) -> dict:
    data = {key: value for key, value in data.items() if key in HomeConditions.model_fields}
    if "workplaces" in data:
        places = usable_places(data["workplaces"])
        said_occupants = occupants_alias(data.get("occupants")) if "occupants" in data else None
        group = {name for place in places if isinstance(place, dict) for name in label_names(place.get("label"))}
        for index, place in enumerate(places):
            if isinstance(place, dict) and ("label" in place or "people" in place):
                place_notes: list[str] = []
                places[index] = read_people(place, place_notes, said_occupants, len(group))
                notes += [f"{place.get('query')}: {note}" for note in place_notes]
        if len(places) > MAX_PLACES:
            def trips(place):
                get = place.get if isinstance(place, dict) else lambda key: getattr(place, key, None)
                return (parse_days(get("days_per_week")) or 5) * (occupants_alias(get("people")) or 1)
            def name(place):
                return place.get("query") if isinstance(place, dict) else getattr(place, "query", "")
            keep = sorted(sorted(range(len(places)), key=lambda i: (-trips(places[i]), i))[:MAX_PLACES])
            dropped = [name(place) for i, place in enumerate(places) if i not in keep]
            notes.append(f"자주 가는 곳은 {MAX_PLACES}곳까지 비교해요. 가는 횟수(인원 × 주 횟수)가 많은 {MAX_PLACES}곳만 쓰고 뺀 장소: "
                         + ", ".join(str(d) for d in dropped))
            places = [places[i] for i in keep]
        data["workplaces"] = places
    if "deal" in data:
        deal = str(data["deal"]).replace(" ", "") if not is_blank(data["deal"]) else ""
        if not deal:
            del data["deal"]
        elif "매매" in deal or "매수" in deal:
            raise ValueError("매매는 지원하지 않아요. 전세나 월세로 적어 주세요.")
        elif "전월세" in deal:
            del data["deal"]  # 둘 중 무엇인지 말하지 않은 것이다
        elif "월세" in deal or "반전세" in deal:
            data["deal"] = "월세"
        elif "전세" in deal:
            data["deal"] = "전세"
    for key, name, limit in (("deposit_max_man", "보증금", 1000000), ("rent_max_man", "월세", 10000),
                             ("assets_man", "모아 둔 돈", 1000000)):
        if key not in data:
            continue
        amount = parse_man(data[key])
        if isinstance(amount, int) and amount > limit and amount % 10000 == 0:
            # 400000000처럼 원 단위로 온 값이다. 만원으로 읽으면 상한을 넘으므로 원으로 본다.
            notes.append(f"{name} {amount:,}은 원 단위로 보고 {amount // 10000:,}만원으로 읽었어요.")
            amount //= 10000
        data[key] = amount
    if "area_m2" in data or "area_pyeong" in data:
        data = read_area(dict(data), notes)
    if "occupants" in data:
        data["occupants"] = occupants_alias(data["occupants"])
    if "rooms" in data:
        data["rooms"] = rooms_alias(data["rooms"])
    if "house_types" in data:
        given_types = data["house_types"]
        if is_blank(data.get("rooms")) and not is_blank(given_types):
            joined = " ".join(map(str, given_types)) if isinstance(given_types, (list, tuple)) else str(given_types)
            found = re.search(r"원룸|투룸|쓰리룸", joined)
            if found:
                data["rooms"] = found[0]
        data["house_types"] = house_type_aliases(data["house_types"], notes)
    if "priority" in data:
        data["priority"] = priority_alias(data["priority"])
    if "household" in data:
        data["household"] = household_alias(data["household"])
    if "family" in data:
        family = data["family"]
        if isinstance(family, str):
            family = None if is_blank(family) else {"stage": family, "kids": family[:30]}
        if isinstance(family, dict):
            family = {key: value for key, value in family.items() if key in Family.model_fields}
            if "stage" in family:
                family["stage"] = stage_alias(family["stage"])
            if "kids" in family:
                family["kids"] = None if is_blank(family["kids"]) else str(family["kids"])[:30]
            if not any(family.values()):
                family = None
        data["family"] = family
    if "arrival_date" in data and data["arrival_date"] is not None:
        given = data["arrival_date"]
        data["arrival_date"] = None if is_blank(given) else parse_date(given)
        if data["arrival_date"] is None and not is_blank(given):
            notes.append(f"기준 날짜 '{given}'{josa(str(given), '을', '를')} 읽지 못해 다음 평일로 봤어요.")
    if "region_queries" in data:
        regions = data["region_queries"]
        if isinstance(regions, str):
            regions = re.split(r"[,/]", regions)
        if isinstance(regions, (list, tuple)):
            regions = [" ".join(str(r).split()) for r in regions if not is_blank(r) and len(str(r).strip()) >= 2][:12]
            regions = regions or None
        data["region_queries"] = regions
    if "top_k" in data:
        digits = re.search(r"\d+", str(data["top_k"]))
        if digits and not isinstance(data["top_k"], bool):
            data["top_k"] = max(1, min(8, int(digits[0])))
        else:
            del data["top_k"]
    if "school_focus" in data:
        data["school_focus"] = read_flag(data["school_focus"])   # 읽을 수 없으면 말하지 않은 것으로 본다(순서를 바꾸지 않고 학원 수 구간을 쓰지 않는 쪽이 안전하다)
    if "deposit_strict" in data:
        data["deposit_strict"] = read_flag(data["deposit_strict"])   # 읽을 수 없으면 말하지 않은 것으로 본다(환산해서 본다)
    if "amenities" in data:
        data["amenities"] = amenity_aliases(data["amenities"], notes)
    if isinstance(data.get("preferences"), str):
        data["preferences"] = [data["preferences"]]
    if isinstance(data.get("preferences"), list) and all(isinstance(p, str) for p in data["preferences"]):
        data["preferences"] = list(dict.fromkeys(data["preferences"])) or None
    return data


def amenity_aliases(given, notes: list[str]) -> list[str] | None:
    """가까이 있기를 바란 시설. 문자열은 목록으로, 별칭은 확인하는 이름으로 바꾼다.
    확인하는 시설이 아닌 값은 빼고 알린다. 3곳을 넘으면 앞의 3개만 쓴다."""
    if is_blank(given):
        return None
    if isinstance(given, str):
        given = [part for part in re.split(r"[,/·、]", given)]
    if not isinstance(given, (list, tuple)):
        return None
    out: list[str] = []
    for value in given:
        if is_blank(value):
            continue
        name = str(value).strip()
        key = name.replace(" ", "")
        name = AMENITY_ALIASES.get(key, key if key in AMENITIES else name)
        if name in AMENITIES:
            if name not in out:
                out.append(name)
        elif key in AMENITY_REDIRECTS:
            if AMENITY_REDIRECTS[key] not in notes:
                notes.append(AMENITY_REDIRECTS[key])   # 다른 항목에서 따로 다루는 말: 반영하지 않고 이유만 알린다
        else:
            notes.append(f"'{name}'{josa(name, '은', '는')} 확인하는 시설이 아니라 반영하지 못했어요.")
    if len(out) > MAX_AMENITIES:
        notes.append(f"가까이 원한 시설은 {MAX_AMENITIES}개까지만 반영했어요.")
        out = out[:MAX_AMENITIES]
    return out or None


def read_flag(given) -> bool | None:
    """true로 읽히는 값만 True. 거짓이거나 읽을 수 없으면 '말하지 않음'(None)이다."""
    text = str(given).strip().lower()
    if isinstance(given, bool):
        return given
    if text in ("true", "yes", "y", "1", "예", "네", "맞음", "중요", "엄격"):
        return True
    return None


def pyeong_to_m2(pyeong) -> float:
    """평 × 3.3을 반올림(.5는 올림). 5평 = 17㎡, 24평 = 79㎡. 전용면적을 평으로 말한 경우와 15평 이하에 쓴다."""
    return float(math.floor(float(pyeong) * 3.3 + 0.5))


PYEONG_FORM_MIN = 16   # 아파트를 찾을 때 이 평 수 이상은 평형(공급면적)으로 읽는다
# 과도기: 에이전트가 평에 3.3을 곱해 area_m2로 보낸 값(24평 → 79)을 평으로 되돌려 읽는다
PYEONG_ECHO = {66: 20, 69: 21, 76: 23, 79: 24, 83: 25, 86: 26, 89: 27, 92: 28, 96: 29, 106: 32, 109: 33, 112: 34}


def pyeong_type_m2(pyeong) -> float:
    """아파트 평형(공급면적)의 보통 전용면적. 24평형 = 59㎡, 33평형 = 84㎡. 그 밖은 공급면적의 76%쯤으로 본다."""
    p = float(pyeong)
    if 23 <= round(p) <= 26:
        return 59.0
    if 31 <= round(p) <= 35:
        return 84.0
    return float(math.floor(p * 3.3 * 0.76 + 0.5))


def pyeong_numbers(value):
    """'24평'·'20~25평형'·[24]·24 → 평 수 목록(값이 둘이면 작은 쪽이 앞). 읽을 수 없으면 None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return [float(value)]
    if isinstance(value, str):
        if value.strip().lower() in BLANKS:
            return None
        found = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", value.replace(",", ""))]
    elif isinstance(value, (list, tuple)):
        found = []
        for item in value:
            part = pyeong_numbers(item)
            if part is None:
                return None
            found += part
    else:
        return None
    if not found or len(found) > 2:
        return None
    if len(found) == 2:
        found.sort()
        if found[0] == found[1]:
            found = found[:1]
    return found


def read_area(data: dict, notes: list[str]) -> dict:
    """크기 입력 정리. 평으로 말한 크기('24평'·'24평형'·'20~25평')는 area_pyeong으로 옮긴다('전용 24평'은 전용면적이라 3.3을 곱한다).
    과도기: 평에 3.3을 곱해 보낸 값(79 → 24평)은 area_pyeong에도 함께 적어 두고, 평형으로 읽을 조건일 때만 쓴다."""
    if "area_pyeong" in data:
        data["area_pyeong"] = None if is_blank(data["area_pyeong"]) else (
            pyeong_numbers(data["area_pyeong"]) or data["area_pyeong"])
    if "area_m2" not in data or is_blank(data["area_m2"]):
        return data
    given = data["area_m2"]
    texts = [given] if isinstance(given, str) else [i for i in given if isinstance(i, str)] if isinstance(given, (list, tuple)) else []
    joined = " ".join(texts)
    if joined and "평" in joined and "전용" not in joined:
        numbers = pyeong_numbers(given)
        if numbers:
            if not data.get("area_pyeong"):
                data["area_pyeong"] = numbers
            data["area_m2"] = None
        return data
    if joined and "전용" in joined:
        return data
    values = area_values(given)
    numeric = (isinstance(values, (list, tuple)) and bool(values)
               and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values))
    single = numeric and (len(values) == 1 or (len(values) == 2 and values[0] == values[1]))
    if single and not data.get("area_pyeong") and float(values[0]) == int(values[0]):
        echo = PYEONG_ECHO.get(int(values[0]))
        if echo:
            data["area_pyeong"] = [float(echo)]
    return data


def area_values(value):
    """'59㎡'·'전용 24평'·'50~70' → 숫자 목록. 전용이라고 적은 평만 3.3을 곱해 반올림한다(그 밖의 평은 area_pyeong으로 옮긴다)."""
    def number(item):
        if isinstance(item, str):
            found = re.search(r"\d+(?:\.\d+)?", item.replace(",", ""))
            if not found:
                return item
            return pyeong_to_m2(found[0]) if "평" in item else float(found[0])
        return item
    if isinstance(value, str):
        if value.strip().lower() in BLANKS:
            return None
        found = re.findall(r"\d+(?:\.\d+)?", value.replace(",", ""))
        return [pyeong_to_m2(n) if "평" in value else float(n) for n in found] or value
    if isinstance(value, (list, tuple)):
        return [number(item) for item in value]
    return value


class HomeWorkplace(StrictModel):
    """자주 가는 곳 1곳(직장·학교·기타)."""
    # 이름은 호환을 위해 workplaces로 두지만 직장·학교·기타를 모두 받는다.
    query: str = Field(min_length=2, max_length=150,
                       description="회사·학교·역 이름이나 주소(예: 판교역, 대전 정부청사역). 지역 이름이 함께 있으면 같은 이름의 장소 가운데 그 지역의 곳을 찾음")
    # 빌더는 빈 칸을 null로 보내기도 한다. null과 ""는 모두 '호칭을 말하지 않음'이다.
    label: str | None = Field(default="", max_length=30,
                              description="누가 가는 곳인지 나타내는 호칭(남편, 아내, 나, 본가 등). 선택. priority의 favor:<label>이 가리키는 값")
    kind: Literal["직장", "학교", "기타"] = Field(default="직장", description="직장(알바 포함)·학교(대학 포함)·기타(본가, 병원 등)")
    days_per_week: int | None = Field(default=None, ge=1, le=7,
        description="주 몇 번 가는지. 순위의 가중치이고, 2회 이하인 곳은 상한을 넘어도 후보에 남음(max_min이 있으면 그 상한을 적용)")
    # 빌더는 빈 칸도 스키마 기본값을 채워 보내므로, '말하지 않음'은 기본값 대신 None으로 받는다.
    # 스키마에 pattern을 두지 않는다. "9:00"처럼 온 값은 서버가 "09:00"으로 고쳐 읽는다.
    people: int | None = Field(
        default=None, ge=1, le=MAX_PEOPLE,
        description="그곳에 함께 가는 사람 수(본인 포함, 1~8). 같이 살 사람 여럿이 같은 학교·직장에 다니면 그 인원. "
                    "비어 있으면 1명. 동네 순서에서 주 횟수 × 인원만큼 비중이 커짐")
    arrive_by: str | None = Field(default=None, description="도착 시각 HH:MM(24시간, 예: 09:00). 비우면 08:30")
    max_min: int | None = Field(default=None, ge=5, le=180,
                                description="편도 상한(분). 선택. 비어 있으면 60분, 주 2회 이하인 곳은 상한 없음")
    leave_time: str | None = Field(
        default=None, description="그곳에서 끝나는 시각 HH:MM(24시간, 예: 22:00). 선택. "
                                  "있으면 그 시각에 출발해 최종 동네로 돌아오는 귀가 시간을 따로 잼(판정에는 쓰지 않음)")
    _notes: list[str] = PrivateAttr(default_factory=list)

    @model_validator(mode="wrap")
    @classmethod
    def read_leniently(cls, data: Any, handler):
        notes: list[str] = []
        if isinstance(data, dict):
            data = clean_place(data, notes)
        place = handler(data)
        place.label = place.label or ""
        if notes:
            place._notes = [*place._notes, *notes]
        return place

    @property
    def weight(self) -> int:
        return self.days_per_week or 5

    @property
    def riders(self) -> int:
        return self.people or 1

    @property
    def trips(self) -> int:
        """이 곳으로 가는 주간 이동 수(인원 × 주 횟수). 순서의 가중치다."""
        return self.weight * self.riders

    @computed_field
    @property
    def hard_limit(self) -> bool:
        """상한을 넘으면 탈락시키는 곳인지. 상한을 직접 말했거나 주 3회 이상(또는 미입력)이면 그렇다."""
        return self.max_min is not None or self.weight > SOFT_DAYS


class Family(StrictModel):
    kids: str | None = Field(default=None, max_length=30, description="자녀 수나 나이(자유 글, 선택). 예: 2명, 5세와 9세")
    stage: Literal["영유아", "초등", "중고등"] | None = Field(
        default=None, description="아이 시기. 영유아=어린이집·소아과, 초등=초등학교·학원·소아과, 중고등=중학교·학원")


class HomeConditions(StrictModel):
    # 스키마의 상한은 8이지만 5곳 이상 오면 가는 횟수(인원 × 주 횟수)가 많은 4곳만 쓴다(오류로 끝내지 않는다).
    workplaces: list[HomeWorkplace] = Field(min_length=1, max_length=8,
        description="자주 가는 곳(직장·학교·기타) 목록. 검색에는 4곳까지 쓰며, 5곳 이상이면 가는 횟수(인원 × 주 횟수)가 많은 4곳을 쓰고 나머지는 보고서에 적음")
    deal: Literal["전세", "월세"] = Field(default="전세", description="전세 또는 월세. 매매는 지원하지 않음")
    deposit_max_man: int | None = Field(default=None, ge=0, le=1000000,
        description="보증금 상한. 만원 단위 정수(4억 = 40000, 2천만 = 2000). 전세는 전세 보증금, 월세는 월세 보증금. "
                    "선택. 비어 있으면 예산으로 거르지 않고 보고서에 가정으로 적음")
    rent_max_man: int | None = Field(default=None, ge=0, le=10000,
        description="월세 상한. 만원 단위 정수(60만 = 60). deal이 월세일 때 쓰는 선택 항목")
    assets_man: int | None = Field(default=None, ge=0, le=1000000,
                                   description="보증금에 먼저 쓸 모아 둔 돈(만원). 선택. 월 부담 계산에만 쓰임")
    # 빌더(Langflow)는 '숫자 또는 목록' 같은 anyOf 스키마를 목록으로만 받아들여서 스키마는 목록 하나로 둔다.
    area_m2: list[float] | None = Field(
        default=None, min_length=1, max_length=2,
        description="전용면적 ㎡ 목록. 선택. [59]처럼 값 하나면 ±5㎡ 범위, [최소, 최대]면 그 범위. "
                    "평으로 말한 크기는 area_pyeong. 비어 있으면 rooms, 함께 살 인원, 가구 순으로 정한 크기")
    area_pyeong: list[Annotated[float, Field(ge=1, le=200)]] | None = Field(
        default=None, min_length=1, max_length=2,
        description="말한 평 수 목록. [24]처럼 값 하나 또는 [최소, 최대]. 아파트를 포함해 찾을 때 16평 이상은 평형(공급면적)으로 읽어 "
                    "전용면적으로 바꿈(24평형 = 전용 59㎡ 안팎). 15평 이하와 원룸·오피스텔·빌라만 찾을 때는 3.3을 곱한 전용면적")
    house_types: list[HouseType] | None = Field(
        default=None, min_length=1, max_length=4,
        description="주택 유형. 빌라 = 연립다세대, 단독주택·다가구 = 단독다가구, 원룸·투룸 = 오피스텔+연립다세대+단독다가구. "
                    "비어 있으면 1인·셰어는 오피스텔·연립다세대·단독다가구, 그 외는 아파트·오피스텔·연립다세대")
    priority: str = Field(default="both",
        description="통근 기준. both = 모두 상한 안(기본), fair = 서로 비슷하게, "
                    "favor:<label> = 그 호칭의 곳을 가깝게(예: favor:아내. workplaces의 label과 같은 글자)")
    family: Family | None = Field(default=None, description="자녀 정보(선택). 있으면 가구를 가족으로 보고 교육 인프라를 아이 시기에 맞춤")
    household: Literal["1인", "신혼", "가족", "셰어"] | None = Field(
        default=None, description="1인=1인가구(교육 인프라 제외), 신혼=신혼·예비부부(어린이집·학원·초등학교·소아과), "
                                  "가족=자녀 있는 가족(family.stage에 맞춰 교육 인프라 선택), "
                                  "셰어=친구·룸메이트와 함께 사는 집(교육 인프라 제외). "
                                  "비어 있으면 자녀 정보, 함께 살 인원, 호칭, 학교 여부, 주택 유형으로 추정하고 결과에 적음")
    occupants: int | None = Field(
        default=None, ge=1, le=8,
        description="그 집에 함께 살 사람 수(본인 포함, 선택). area_m2가 비어 있을 때의 기본 크기와 가구 추정에 쓰임")
    rooms: Literal["원룸", "투룸", "쓰리룸"] | None = Field(
        default=None, description="말한 방 구성(선택). area_m2가 비어 있으면 이 구성의 크기로 찾음")
    arrival_date: date | None = Field(default=None,
        description="통근을 계산할 평일 날짜(YYYY-MM-DD). 선택. 비어 있으면 다음 평일")
    region_queries: list[str] | None = Field(default=None, min_length=1, max_length=12,
        description="찾을 지역 목록(선택, 예: [\"서울 성동구\"]). 비어 있으면 자주 가는 곳 주변에서 찾음")
    top_k: int = Field(default=5, ge=1, le=8, description="보여 줄 동네 수(1 이상 8 이하, 기본 5)")
    school_focus: bool | None = Field(default=None,
        description="입시·교과학원 접근성 중시 여부(선택, 기존 호환). true면 조건에 맞는 동네 안에서 반경 1km 학원 수 구간을 반영. 학교 거리·학교 수준과는 별개")
    ranking_goal: Literal["commute", "cost", "academy"] | None = Field(default=None,
        description="추천 우선순위(선택). commute=기존 priority의 통근 기준, cost=전세 비용 또는 월세 환산 월 부담, academy=입시·교과학원 접근성. 조건 충족·근거 수준이 같은 묶음 안에서 적용")
    preferences: list[Literal["school_distance", "safety", "school_quality"]] | None = Field(
        default=None, max_length=3,
        description="추가 요구 중 현재 직접 평가하지 않는 항목. school_distance=학교 거리·통학로, safety=밤길 안전·치안, school_quality=학군·학교 수준. 학원 수와 구분해 미확인 안내를 표시")
    amenities: list[Literal[*AMENITIES]] | None = Field(
        default=None, max_length=MAX_AMENITIES,
        description="가까이 있기를 바란다고 말한 생활 시설(선택, 최대 3개). 보여 주는 동네마다 대표 단지 반경 안 개수를 표시하며 "
                    "순서에는 쓰지 않음. 지하철역·학교·학원은 다른 항목에서 다룸")
    deposit_strict: bool | None = Field(default=None,
        description="월세 보증금 상한을 엄격히 볼지 여부(선택). true면 보증금이 상한 이하인 계약만 예산 안으로 셈. "
                    "비어 있으면 상한을 넘는 만큼을 연 5%로 월세에 더해 비교하고 상한의 2배까지 봄")
    _notes: list[str] = PrivateAttr(default_factory=list)

    @model_validator(mode="wrap")
    @classmethod
    def read_leniently(cls, data: Any, handler):
        notes: list[str] = []
        if isinstance(data, dict):
            data = clean_conditions(data, notes)
        conditions = handler(data)
        if notes:
            conditions._notes = [*notes, *conditions._notes]
        return conditions

    @field_validator("area_m2", mode="before")
    @classmethod
    def widen_single_area(cls, value):
        """'59㎡ 정도'처럼 한 값만 오면 ±5㎡로 넓힌다. 최소=최대도 같은 뜻으로 본다. 최소·최대가 뒤집혀 오면 바로 놓는다."""
        value = area_values(value)
        numbers = (int, float)
        if isinstance(value, numbers) and not isinstance(value, bool):
            center = float(value)
        elif isinstance(value, (list, tuple)) and len(value) == 1 and isinstance(value[0], numbers):
            center = float(value[0])
        elif (isinstance(value, (list, tuple)) and len(value) == 2
              and all(isinstance(v, numbers) and not isinstance(v, bool) for v in value)):
            if float(value[0]) != float(value[1]):
                return sorted(float(v) for v in value)
            center = float(value[0])
        else:
            return value
        return [max(1.0, center - AREA_SPREAD_M2), center + AREA_SPREAD_M2]

    @model_validator(mode="after")
    def validate_conditions(self):
        notes: list[str] = []
        if self.ranking_goal == "academy":
            self.school_focus = True
        elif self.ranking_goal is None and self.school_focus and set(self.preferences or ()) & {"school_distance", "school_quality"}:
            self.school_focus = None
            notes.append("학교 거리·학교 수준 요구를 학원 수 우선순위로 바꾸지 않았어요.")
        given_labels = [w.label.strip() for w in self.workplaces]
        for index, workplace in enumerate(self.workplaces, 1):
            workplace.label = workplace.label.strip()
            if not workplace.label:
                same_kind = [w for w in self.workplaces[:index] if w.kind == workplace.kind]
                workplace.label = f"{workplace.kind}{len(same_kind)}"
        # 학교도 알바도 '본인'이 가는 것처럼 호칭이 겹치면 오류 대신 종류를 붙여 구분한다(본인·학교, 본인·직장).
        labels = [w.label for w in self.workplaces]
        for workplace in self.workplaces:
            if labels.count(workplace.label) > 1:
                workplace.label = f"{workplace.label}·{workplace.kind}"
        labels = [w.label for w in self.workplaces]
        for index, workplace in enumerate(self.workplaces, 1):
            if labels.count(workplace.label) > 1:
                workplace.label = f"{workplace.label}{index}"
        self.priority = self._resolve_priority(given_labels, notes)
        if self.house_types:
            self.house_types = list(dict.fromkeys(self.house_types))
        if self.area_m2 and not (0 < self.area_m2[0] <= self.area_m2[1] <= 1000):
            raise ValueError("면적은 0보다 크고 1000㎡ 이하인 값으로 적어 주세요.")
        if notes:
            self._notes = [*self._notes, *notes]
        return self

    @property
    def academy_ranking(self) -> bool:
        """새 우선순위가 없을 때는 기존 school_focus 동작을 유지한다."""
        return self.ranking_goal == "academy" or (self.ranking_goal is None and self.school_focus is True)

    def _resolve_priority(self, given_labels: list[str], notes: list[str]) -> str:
        """favor:<호칭>을 실제 장소에 잇는다. 호칭이 겹쳐 서버가 이름을 바꾼 경우(나 → 나·학교)와
        호칭 대신 종류·장소 이름을 쓴 경우를 받아 주고, 끝내 못 찾으면 both로 바꾸고 가정에 적는다."""
        priority = priority_alias(self.priority)
        if priority in ("both", "fair"):
            return priority
        target = priority.split(":", 1)[1]
        places = self.workplaces
        if target in [w.label for w in places]:
            return f"favor:{target}"
        squeezed = target.replace(" ", "")
        rules = (
            lambda i, w: given_labels[i] == target,                       # 이름을 바꾸기 전 호칭
            lambda i, w: target in re.split(r"[·+]", w.label),             # 나·학교의 '학교', 나+상욱의 '나'
            lambda i, w: bool(given_labels[i]) and given_labels[i] in target,  # '아내 직장'처럼 호칭에 말을 덧붙임
            lambda i, w: kind_alias(target) == w.kind and (target == "기타" or w.kind != "기타"),  # 종류로 가리킴
            lambda i, w: squeezed in w.query.replace(" ", "") or w.query.replace(" ", "") in squeezed,  # 장소 이름
        )
        for rule in rules:
            matched = [w for i, w in enumerate(places) if rule(i, w)]
            if not matched:
                continue
            pick = max(matched, key=lambda w: w.trips)  # 같은 횟수면 먼저 적은 곳
            if len(matched) > 1:
                notes.append(f"'{target} 쪽 가깝게'에 해당하는 곳이 여러 곳이라 주 횟수가 많은 {pick.label}({pick.query}) "
                             "기준으로 봤어요.")
            return f"favor:{pick.label}"
        notes.append(f"'{target} 쪽 가깝게'의 '{target}'{josa(target, '이', '가')} 어느 곳인지 알 수 없어 "
                     "'모두 상한 안' 기준으로 봤어요. 자주 가는 곳의 '누가' 칸과 같은 이름으로 적어 주세요.")
        return "both"

    @property
    def area_given(self) -> bool:
        """크기를 ㎡나 평으로 직접 말했는가."""
        return self.area_m2 is not None or self.area_pyeong is not None

    @property
    def budget_given(self) -> bool:
        return self.deposit_max_man is not None or self.rent_max_man is not None

    def people(self) -> list[str]:
        """직장·학교에 다니는 서로 다른 사람의 호칭. 서버가 붙인 이름표(직장1)는 빼고, 나·본인 같은 말은 한 사람으로 센다.
        '나+상욱+환'처럼 한 칸에 여럿이 적힌 호칭은 이름마다 센다."""
        found: list[str] = []
        for workplace in self.workplaces:
            if workplace.kind == "기타":
                continue
            found += [name for name in label_names(workplace.label) if name not in found]
        return found

    def _infer_household(self, has_kids: bool, people: list[str]) -> tuple[str, str]:
        """가구를 말하지 않았을 때의 추정과 그 이유 한 문장. 크기를 키우는 건 말한 인원뿐이고, 호칭·학교·주택 유형은 신혼 추정을 막기만 한다."""
        if has_kids:
            return "가족", "자녀 정보가 있어 자녀 있는 가족으로 보고 교육 인프라를 확인했습니다."
        if self.occupants == 1:
            return "1인", "함께 사는 인원이 1명이라 1인가구로 보고 생활 편의 인프라(편의점·약국)를 확인했습니다."
        if any(COUPLE.search(w.label) for w in self.workplaces):
            return "신혼", ("호칭으로 부부·연인으로 보고 신혼·맞벌이 가구로 교육 인프라"
                          "(어린이집·학원·초등학교·소아과)까지 확인했습니다.")
        if self.occupants and self.occupants >= 2:
            return "셰어", (f"함께 살 인원이 {self.occupants}명이라 함께 사는 집으로 봤어요. "
                          "교육 시설은 빼고 편의 시설을 확인했어요.")
        together = max((w.riders for w in self.workplaces if w.kind != "기타"), default=1)
        if together >= 2:
            return "셰어", (f"같은 곳에 {together}명이 함께 다녀 함께 사는 집으로 봤어요. "
                          "교육 시설은 빼고 편의 시설을 확인했어요.")
        share = ("호칭이 여러 사람(" + ", ".join(people) + ")이라 함께 사는 집으로 봤어요. "
                 "교육 시설은 빼고 편의 시설을 확인했어요.")
        has_school = any(w.kind == "학교" for w in self.workplaces)
        room_signal = (self.rooms is not None or has_school
                       or (self.house_types is not None and set(self.house_types) == set(ROOM_TYPES)))
        if room_signal:
            if len(people) >= 2:
                return "셰어", share
            if has_school:
                return "1인", "학교와 알바를 한 사람이 다니는 것으로 보고 1인가구로 찾았어요."
            return "1인", "원룸·투룸을 찾는 것으로 보여 1인가구로 보고 생활 편의 인프라(편의점·약국)를 확인했습니다."
        if len(people) >= 2:
            return "셰어", share
        jobs = [w for w in self.workplaces if w.kind == "직장"]
        if len(jobs) >= 2 and all(w.weight >= 4 for w in jobs):
            return "신혼", ("주 4회 이상 가는 직장이 2곳이라 맞벌이 2인 가구로 봤어요. 교육 인프라"
                          "(어린이집·학원·초등학교·소아과)까지 확인했습니다.")
        why = ("자주 가는 곳이 1곳이라" if len(self.workplaces) == 1 else
               "함께 사는 사람이 따로 보이지 않아")
        return "1인", f"{why} 1인가구로 보고 생활 편의 인프라(편의점·약국)를 확인했습니다."

    def resolve_area(self, house_types) -> tuple[list[float] | None, str | None]:
        """말한 크기를 전용면적 범위로. (범위 또는 None, 평형으로 읽었을 때의 가정 한 문장).
        평으로 말했고 최솟값이 16평 이상이며 아파트를 포함해 찾고 방 구성이 원룸·투룸이 아니면 평형(공급면적)으로 읽는다.
        그 밖의 평은 3.3을 곱한 전용면적이고 범위를 넓히지 않는다. ㎡와 평이 함께 오면 서로 맞을 때만(±1㎡) 평을 쓴다."""
        area, pyeong = self.area_m2, self.area_pyeong
        if pyeong and area is not None and abs((area[0] + area[1]) / 2 - sum(pyeong) / len(pyeong) * 3.3) > 1:
            pyeong = None   # 다른 크기를 둘 다 말했으면 ㎡가 이긴다
        if not pyeong:
            return (list(area) if area is not None else None), None
        low, high = min(pyeong), max(pyeong)
        if low >= PYEONG_FORM_MIN and "아파트" in house_types and self.rooms not in ("원룸", "투룸"):
            typical = (pyeong_type_m2(low), pyeong_type_m2(high))
            result = [max(1.0, typical[0] - AREA_SPREAD_M2), typical[1] + AREA_SPREAD_M2]
            size = span(f"{low:g}", f"{high:g}") + "평형"
            exact = (pyeong_to_m2(low), pyeong_to_m2(high))
            if low == high:
                ask = f"{exact[0]:g}㎡쯤이어야 하면 '전용 {exact[0] - AREA_SPREAD_M2:g}∼{exact[0] + AREA_SPREAD_M2:g}㎡'"
            else:
                ask = f"{span(f'{exact[0]:g}', f'{exact[1]:g}')}㎡여야 하면 '전용 {span(f'{exact[0]:g}', f'{exact[1]:g}')}㎡'"
            line = (f"아파트 {size}은 보통 전용 {span(f'{typical[0]:g}', f'{typical[1]:g}')}㎡라 "
                    f"전용 {span(f'{result[0]:g}', f'{result[1]:g}')}㎡로 찾았어요. 전용면적이 {ask}처럼 범위로 말해 주세요.")
            return result, line
        if low == high:
            center = pyeong_to_m2(low)
            return [max(1.0, center - AREA_SPREAD_M2), center + AREA_SPREAD_M2], None
        return [max(1.0, pyeong_to_m2(low)), pyeong_to_m2(high)], None

    def normalized(self, now: datetime | None = None):
        now = now or datetime.now(KST)
        now = now.astimezone(KST)
        assumptions = list(self._notes)
        household, occupants = self.household, self.occupants
        has_kids = bool(self.family and (self.family.kids or self.family.stage))
        people = self.people()
        if household is None:
            household, line = self._infer_household(has_kids, people)
            assumptions.append(line)
        elif household == "1인" and occupants and occupants >= 2:
            household = "셰어"
            assumptions.append(f"1인가구라고 하셨지만 함께 살 인원이 {occupants}명이라 친구·룸메이트와 함께 사는 집으로 봤어요.")
        elif household == "가족" and not (self.family and self.family.stage):
            assumptions.append("아이 시기를 몰라 어린이집·학원·초등학교·소아과를 모두 확인했습니다.")
        said_occupants = occupants   # 크기는 말한 인원으로만 정한다(아래에서 채우는 2명은 크기에 쓰지 않는다)
        if household == "셰어" and occupants is None and self.household == "셰어":
            occupants = max(2, len(people), max(w.riders for w in self.workplaces))
        house_types = self.house_types
        types_assumed = house_types is None
        if types_assumed:
            # 1인 원룸 계약은 다가구가 가장 많다(2026.09~11 광진구 월세 신규: 다가구 1,702·빌라 566·오피스텔 325건).
            house_types = list(ROOM_TYPES) if household in ROOM_HOUSEHOLDS else list(FAMILY_TYPES)
        area, pyeong_line = self.resolve_area(house_types)
        area_given = area is not None
        if area is None:
            area = default_area(household, said_occupants, self.rooms)
        if types_assumed:
            assumptions.append(f"주택 유형은 {'·'.join(house_types)}로 찾았습니다.")
        if pyeong_line:
            assumptions.append(pyeong_line)
        if "단독다가구" in house_types:
            if household == "1인" or (household == "셰어" and area[1] <= SHARE_DETACHED_MAX_M2):
                assumptions.append("단독·다가구는 국토부 자료에 면적이 없어 크기로 거르지 않고 동네 시세에 함께 넣었습니다.")
            elif household == "셰어":
                assumptions.append("단독·다가구는 면적 자료가 없어 투룸·쓰리룸인지 알 수 없으므로 예산 판단에서 뺐어요.")
            else:
                assumptions.append("단독·다가구는 국토부 자료에 면적이 없어 방 크기를 알 수 없으므로 예산 판단에서 뺐어요.")
        if not area_given:
            assumptions.append(area_reason(household, said_occupants, self.rooms, area))
        # 예산은 지어내지 않는다. 말하지 않은 쪽은 거르지 않고, 시세는 참고로만 보여 준다.
        deposit, rent = self.deposit_max_man, self.rent_max_man
        if deposit is None and rent is None:
            assumptions.append("예산을 적지 않아 예산으로 거르지 않고 비용을 비교했습니다." if self.ranking_goal == "cost" else
                               "예산을 적지 않아 예산으로 거르지 않고 통근 기준으로 골랐습니다. 시세는 참고로 보여 드려요.")
        elif self.deal == "월세" and rent is None:
            assumptions.append("월세 상한을 적지 않아 보증금으로만 걸렀습니다.")
        elif self.deal == "월세" and deposit is None:
            assumptions.append("보증금 상한을 적지 않아 월세로만 걸렀습니다.")
        if self.deal == "월세" and deposit is not None and self.deposit_strict:
            assumptions.append("보증금이 상한 이하인 계약만 예산 안으로 봤어요.")
        if household == "셰어" and (deposit is not None or rent is not None):
            assumptions.append("보증금·월세는 집 전체 금액으로 봤어요. 1인당 금액이면 합친 금액을 알려 주세요.")
        assumptions += [PREFERENCE_NOTES[p] for p in self.preferences or ()]
        places = []
        for workplace in self.workplaces:
            assumptions += [f"{workplace.label}: {note}" for note in workplace._notes]
            update = {}
            if workplace.arrive_by is None:
                update["arrive_by"] = "08:30"
                assumptions.append(f"{workplace.label}: 08:30 도착을 가정했습니다.")
            if not workplace.hard_limit:
                assumptions.append(f"{workplace.label}: 주 {workplace.weight}회라 상한 없이 통근 시간만 비교했습니다.")
            elif workplace.max_min is None:
                update["max_min"] = 60
                assumptions.append(f"{workplace.label}: 편도 상한 60분을 가정했습니다.")
            if workplace.riders >= 2 and len(self.workplaces) >= 2:
                assumptions.append(f"{workplace.label}: {workplace.riders}명이 주 {workplace.weight}회 가는 곳이라 "
                                   f"주 {workplace.trips}회만큼 비중을 뒀어요.")
            places.append(workplace.model_copy(update=update))
        if household == "셰어" and len(people) >= 2 and all(w.people is None for w in self.workplaces):
            for workplace in self.workplaces:   # 주인 없는 학교: 몇 명이 다니는지 알 수 없어 한 사람으로 봤다
                if workplace.kind == "학교" and not label_names(workplace.label):
                    assumptions.append(f"{workplace.query}: 한 사람이 다니는 곳으로 봤어요. 함께 다니면 몇 명인지 알려 주세요.")

        def arrival_times(day: date) -> list[datetime]:
            return [datetime(day.year, day.month, day.day, *map(int, w.arrive_by.split(":")), tzinfo=KST)
                    for w in places]

        next_weekday = now.date() + timedelta(days=1)
        while next_weekday.weekday() >= 5:
            next_weekday += timedelta(days=1)
        target = self.arrival_date
        if target is None:
            target = next_weekday
            assumptions.append(f"기준 날짜는 다음 평일 {target.isoformat()}이에요. 공휴일인지는 확인하지 않았어요.")
        else:
            # 에이전트는 오늘 날짜를 모른다. 쓸 수 없는 날짜는 오류로 끝내지 않고 다음 평일로 바꿔 계산한다.
            times = arrival_times(target)
            if target.weekday() >= 5:
                reason = "주말이라"
            elif min(times) <= now:
                reason = "이미 지난 날짜라"
            elif max(times) > now + timedelta(days=7):
                reason = "7일보다 먼 날짜라 대중교통 시간표를 확인할 수 없어"
            else:
                reason = None
            if reason:
                assumptions.append(f"기준 날짜 {target.isoformat()}{josa(target.isoformat(), '은', '는')} {reason} "
                                   f"다음 평일 {next_weekday.isoformat()}로 계산했어요. 공휴일인지는 확인하지 않았어요.")
                target = next_weekday
        arrivals = [arrival.isoformat() for arrival in arrival_times(target)]
        result = self.model_copy(update={"workplaces": places, "house_types": house_types, "area_m2": area,
                                         "area_pyeong": None,
                                         "deposit_max_man": deposit, "rent_max_man": rent,
                                         "arrival_date": target, "household": household,
                                         "occupants": occupants})
        return result, assumptions, arrivals


# ---------------------------------------------------------------------------
# 검증 오류를 사람이 읽는 글로
# ---------------------------------------------------------------------------
FIELD_NAMES = {"workplaces": "자주 가는 곳", "query": "장소 이름", "label": "누가", "kind": "종류",
               "days_per_week": "주 몇 회", "people": "함께 가는 인원", "arrive_by": "도착 시각", "max_min": "최대 통근", "deal": "거래",
               "deposit_max_man": "보증금(예산)", "rent_max_man": "월세", "assets_man": "모아 둔 돈", "area_m2": "크기", "area_pyeong": "크기(평)",
               "house_types": "주택 유형", "priority": "통근 기준", "family": "아이 정보", "stage": "아이 시기",
               "kids": "자녀", "household": "가구", "occupants": "함께 살 인원", "rooms": "방 구성", "arrival_date": "기준 날짜", "leave_time": "끝나는 시각", "region_queries": "찾을 지역",
               "top_k": "보여 줄 동네 수", "school_focus": "학원 접근성이 중요한지",
               "ranking_goal": "추천 우선순위", "preferences": "추가 요구", "amenities": "가까이 원한 시설",
               "deposit_strict": "보증금 상한 엄격히"}


def field_name(loc: tuple) -> str:
    parts = []
    for index, part in enumerate(loc):
        if isinstance(part, int):
            if index and loc[index - 1] == "workplaces":
                parts[-1] = f"자주 가는 곳 {part + 1}"
            continue
        parts.append(FIELD_NAMES.get(part, str(part)))
    return "의 ".join(parts) or "조건 전체"


def error_message(item: dict) -> str:
    kind, context = item.get("type", ""), item.get("ctx") or {}
    if kind == "missing":
        return "값이 필요해요."
    if kind == "value_error":
        return str(context.get("error") or item.get("msg") or "값을 읽지 못했어요.")
    if kind in ("string_too_short", "too_short"):
        return ("1곳 이상 적어 주세요." if kind == "too_short" else f"{context.get('min_length', 2)}자 이상으로 적어 주세요.")
    if kind in ("string_too_long", "too_long"):
        limit = context.get("max_length")
        return f"너무 길어요({limit}{'개' if kind == 'too_long' else '자'}까지)."
    if kind in ("greater_than_equal", "greater_than"):
        return f"{context.get('ge', context.get('gt'))} 이상이어야 해요."
    if kind in ("less_than_equal", "less_than"):
        return f"{context.get('le', context.get('lt'))} 이하여야 해요."
    if kind == "literal_error":
        return f"{context.get('expected', '정해진 값')} 중 하나여야 해요."
    if kind.startswith(("int_", "float_")):
        return "숫자로 적어 주세요."
    if kind.startswith("string_"):
        return "글자로 적어 주세요."
    if kind.startswith(("date_", "datetime_")):
        return "YYYY-MM-DD 날짜로 적어 주세요."
    if kind in ("list_type", "dict_type", "model_type", "model_attributes_type"):
        return "형식이 맞지 않아요."
    if kind == "extra_forbidden":
        return "서버가 모르는 칸이에요."
    return "값을 읽지 못했어요."


def explain_errors(error: ValidationError) -> list[dict]:
    """검증 오류를 '어느 칸이 왜 틀렸는지'로 바꾼다. field는 JSON 경로, name은 양식의 칸 이름이다."""
    fields = []
    for item in error.errors(include_url=False):
        loc = tuple(item.get("loc") or ())
        entry = {"field": ".".join(map(str, loc)), "name": field_name(loc), "message": error_message(item)}
        given = item.get("input")
        if isinstance(given, (str, int, float)) and not isinstance(given, bool) and item.get("type") != "missing":
            entry["given"] = str(given)[:40]
        fields.append(entry)
    return fields


def recent_months(now: datetime | None = None):
    today = (now or datetime.now(KST)).date()
    month = today.year * 12 + today.month - 1
    return [f"{(month - offset) // 12:04d}{(month - offset) % 12 + 1:02d}" for offset in (3, 2, 1)]


def backfill_months(now: datetime | None = None):
    """근거가 적은 동네를 보강할 때 더 보는 4~6개월 전 달(recent_months 바로 앞 석 달)."""
    today = (now or datetime.now(KST)).date()
    month = today.year * 12 + today.month - 1
    return [f"{(month - offset) // 12:04d}{(month - offset) % 12 + 1:02d}" for offset in (6, 5, 4)]


def parse_money(value: str | float | None) -> float | None:
    text = ("" if value is None else str(value)).strip().replace(",", "")
    if not re.fullmatch(r"\d+(?:\.\d+)?", text):
        return None
    return float(text)
