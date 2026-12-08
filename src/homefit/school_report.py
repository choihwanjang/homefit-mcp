"""보고서의 학교 부분(생활 칸 한 줄, '## 학교' 절, 확인할 점, 데이터 기준).

순위·점수·등급·'좋은 학군' 같은 말은 쓰지 않는다. 숫자는 공시 값 그대로이고, 서버가 새로 만드는 숫자는
걷는 시간 어림값뿐이다. 학교 값은 동네 순위에 쓰지 않는다(이 모듈은 이미 정해진 결과를 글로만 옮긴다).
"""
from __future__ import annotations

from .conditions import josa
from .schools import FAR_WALK_MIN, OVERCROWDED_PER_CLASS, SMALL_SCHOOL_STUDENTS, has_section

SCHOOL_SHORT = (("초등학교", "초"), ("중학교", "중"), ("고등학교", "고"))
GRAD_NOTE = "졸업생 진학 인원은 학교가 공시한 값이에요. 학생 수가 적으면 해마다 크게 달라지고, 학교의 교육 수준을 뜻하지 않아요."
SCHOOL_HEAD = ("통학구역과 학교군은 해마다 바뀔 수 있어요. 계약 전에 주소로 교육지원청이나 "
               "학구도안내서비스(schoolzone.emac.kr)에서 확인하세요.")
# 학생 수를 보여 줄 차례인데 값이 없을 때만 덧붙이는 문장. 이유가 다르면 문장도 다르다.
GAP_FAILED = "학생 수는 이번에 확인하지 못했어요."
GAP_UNLINKED = "학교알리미 공시에서 이 학교를 찾지 못해 학생 수는 싣지 못했어요."
GAP_EMPTY = "이 학교의 학생 수는 아직 공시되지 않았어요."
NOT_FOUND_ZONE = "이 주소의 통학구역을 자료에서 찾지 못했어요. 교육지원청에 확인하세요."
NOT_FOUND_MIDDLE = "이 주소의 중학교군을 자료에서 찾지 못했어요. 교육지원청에 확인하세요."


def short_school(name: str) -> str:
    for full, short in SCHOOL_SHORT:
        if name.endswith(full) and len(name) > len(full):
            return name[:-len(full)] + short
    return name


def walk_phrase(school: dict | None) -> str | None:
    return None if not school or school.get("walk_min") is None else f"약 {school['walk_min']}분"


def with_walk(school: dict, joiner: str = " ") -> str:
    when = walk_phrase(school)
    return f"{joiner}{when}" if when else ""


def nearest_cell(near: dict | None, missing: str) -> str:
    if not near:
        return missing
    return f"가까운 {short_school(near['name'])}{with_walk(near)}(통학구역 미확인)"


def school_cell(school: dict) -> str | None:
    """표의 '생활' 칸에 들어가는 통학구역 한 줄."""
    plan = school.get("plan") or {}
    if plan.get("middle_line"):
        block = school.get("middle")
        if not block:
            return None
        if block["status"] == "zone" and block["schools"]:
            first = block["schools"][0]
            if block["count"] == 1:
                return f"중학구 {short_school(first['name'])}{with_walk(first)}"
            return f"중학교군 {block['count']}곳·가장 가까운 {short_school(first['name'])}{with_walk(first)}"
        return nearest_cell(block.get("nearest"), "중학교군 미확인")
    if plan.get("elem_line"):
        block = school.get("elementary")
        if not block:
            return None
        if block["status"] == "zone" and block["schools"]:
            names = [short_school(s["name"]) for s in block["schools"]]
            if block["joint"]:
                return f"통학구역 {'·'.join(names)}(공동)"
            if block["varies"]:
                return f"통학구역 {names[0]}(단지에 따라 {'·'.join(short_school(n) for n in block['varies'])})"
            return f"통학구역 {names[0]}{with_walk(block['schools'][0])}"
        return nearest_cell(block.get("nearest"), "통학구역 미확인")
    return None


def zone_month(value: str | None) -> str | None:
    text = str(value or "")
    return f"{text[:4]}.{text[5:7]}" if len(text) >= 7 and text[:4].isdigit() and text[5:7].isdigit() else (text or None)


def facts_text(facts: dict | None, header_year: int | None) -> str | None:
    if not facts or (facts.get("students") is None and facts.get("per_class") is None):
        return None
    parts = []
    if facts.get("students") is not None:
        parts.append(f"전교생 {facts['students']:,}명")
    if facts.get("per_class") is not None:
        parts.append(f"학급당 {facts['per_class']:.1f}명")
    year = facts.get("year")
    note = f"({year}년 공시)" if year and header_year and year != header_year else ""
    return ", ".join(parts) + note


def gap_sentence(school: dict, header_year: int | None) -> str | None:
    """학생 수가 없는 이유 한 문장. 값이 있거나, 키도 캐시도 없어 값 자체를 받지 않은 경우(문장 없음)는 None."""
    if facts_text(school.get("facts"), header_year):
        return None
    if school.get("facts_gap") == "failed":
        return GAP_FAILED
    if school.get("facts_gap") == "unlinked":
        return GAP_UNLINKED
    return GAP_EMPTY if school.get("facts") else None   # 이었지만 학생 수 공시가 비어 있음(새 학교 등)


def attrs_text(school: dict) -> str:
    facts = school.get("facts") or {}
    parts = [p for p in (facts.get("coedu"), school.get("founding") or facts.get("founding")) if p]
    return f"({', '.join(parts)})" if parts else ""


def school_facts_years(results: list[dict]) -> list[int]:
    years = []
    for item in results:
        school = (item.get("life") or {}).get("school") or {}
        for key in ("elementary", "middle"):
            for entry in (school.get(key) or {}).get("schools") or []:
                year = (entry.get("facts") or {}).get("year")
                if year:
                    years.append(year)
    return years


def nearby_text(kind: str, near: dict | None) -> str:
    text = f"{kind}: 이 주소의 {'통학구역' if kind == '초등학교' else '중학교군'}을 자료에서 찾지 못했어요."
    if near:
        text += f" 가까운 학교는 {near['name']}" + (f", 걸어서 {walk_phrase(near)}(직선거리 어림)" if walk_phrase(near) else "") + "이에요."
    return text


def elementary_lines(elementary: dict, plan: dict, header_year) -> list[str]:
    if elementary["status"] != "zone":
        return [nearby_text("초등학교", elementary.get("nearest"))]
    listed = elementary["schools"]
    if elementary["joint"]:
        pieces = []
        for s in listed:
            detail = ", ".join(p for p in (walk_phrase(s) and f"걸어서 {walk_phrase(s)}",
                                           facts_text(s.get("facts"), header_year)) if p)
            pieces.append(s["name"] + (f"({detail})" if detail else ""))
        text = "초등학교: 공동통학구역이에요. " + " · ".join(pieces) + "."
    else:
        s = listed[0]
        text = f"초등학교: {s['name']}"
        if walk_phrase(s):
            text += f", 걸어서 {walk_phrase(s)}(직선거리 어림)"
        text += "."
        stat = facts_text(s.get("facts"), header_year)
        if stat:
            text += f" {stat}."
    if elementary["varies"]:
        text += f" 단지에 따라 통학구역이 {'·'.join(elementary['varies'])}인 곳도 있어요."
    for s in listed:
        sentence = gap_sentence(s, header_year)
        if sentence:
            text += f" {short_school(s['name'])}: {sentence}" if elementary["joint"] else f" {sentence}"
    lines = [text]
    if plan.get("care"):
        for s in listed:
            care = (s.get("facts") or {}).get("care") or {}
            parts = []
            for label, key in (("오후", "pm"), ("저녁", "dinner")):
                rooms = (care.get(key) or {}).get("rooms")
                if rooms:
                    kids = (care.get(key) or {}).get("students")
                    parts.append(f"{label} {rooms}실" + (f"(참여 {kids}명)" if kids is not None else ""))
            if parts:
                who = f"({short_school(s['name'])})" if elementary["joint"] else ""
                lines.append(f"돌봄교실{who}: {', '.join(parts)}.")
    return lines


def middle_lines(middle: dict, plan: dict, header_year) -> tuple[list[str], bool]:
    if middle["status"] != "zone":
        return [nearby_text("중학교", middle.get("nearest"))], False
    listed = middle["schools"]
    first = listed[0]
    lines, grad_shown = [], False
    if middle["count"] == 1:
        lines.append(f"중학교: {middle['zone_name']}(배정 학교 1곳) {first['name']}{attrs_text(first)}"
                     + (f", {walk_phrase(first)}." if walk_phrase(first) else "."))
    elif plan.get("middle_facts"):
        lines.append(f"중학교: {middle['zone_name']} {middle['count']}곳 가운데 배정돼요"
                     "(추첨·근거리 등 방식은 교육지원청마다 달라요).")
        near = " · ".join(f"{s['name']}{attrs_text(s)}{with_walk(s)}" for s in listed)
        lines.append(f"    - 가까운 순: {near}" + (f" · 그 밖 {middle['rest']}곳" if middle["rest"] else ""))
    else:
        near_text = f"{first['name']}{with_walk(first)}"
        lines.append(f"중학교: {middle['zone_name']} {middle['count']}곳 가운데 배정돼요. "
                     f"가까운 중학교는 {near_text}{josa(near_text, '이에요', '예요')}.")
    if plan.get("middle_facts"):
        for s in listed[:2]:
            stat = facts_text(s.get("facts"), header_year)
            if stat:
                lines.append(f"{s['name']}: {stat}.")
            elif gap_sentence(s, header_year):
                lines.append(f"{s['name']}: {gap_sentence(s, header_year)}")
    if plan.get("grad"):
        for s in listed[:2]:
            grads = (s.get("facts") or {}).get("graduates")
            if not grads or not grads.get("groups"):
                continue
            pieces = [f"{name} {count:,}명" for name, count in grads["groups"] if count]
            rest = grads["total"] - sum(count for _, count in grads["groups"])
            if rest > 0:
                pieces.append(f"그 밖 {rest:,}명")
            year = (s.get("facts") or {}).get("year")
            lines.append(f"{s['name']} 졸업생 {grads['total']:,}명의 진학" + (f"({year}년 공시)" if year else "")
                         + f": {', '.join(pieces)}.")
            grad_shown = True
    return lines, grad_shown


def school_item_lines(item: dict, header_year: int | None) -> tuple[list[str], bool]:
    """동네 하나의 학교 줄들과 졸업생 진학 줄이 있었는지."""
    school = (item.get("life") or {}).get("school") or {}
    plan = school.get("plan") or {}
    if not has_section(plan):
        return [], False
    lines, grad_shown = [], False
    if school.get("elementary") and plan.get("elem_facts"):
        lines += elementary_lines(school["elementary"], plan, header_year)
    if school.get("middle") and (plan.get("middle_brief") or plan.get("middle_facts")):
        more, grad_shown = middle_lines(school["middle"], plan, header_year)
        lines += more
    high = school.get("high")
    if high and plan.get("high"):
        if high["status"] == "equalized":
            kind = f"일반고 {high['general']}곳" if high.get("general") is not None else f"고등학교 {high['count']}곳"
            lines.append(f"고등학교: 평준화 지역이에요. {high['zone_name']}({kind}).")
        elif high["status"] == "non_equalized":
            lines.append("고등학교: 비평준화 지역이에요(학교별로 지원·선발).")
    return lines, grad_shown


def school_section(results: list[dict]) -> list[str]:
    """'## 학교' 절. 가족과, 아이 시기를 적은 신혼에게만 나온다(해당 동네가 없으면 빈 목록)."""
    years = school_facts_years(results)
    header_year = max(years) if years else None
    body, grad_any, zone_date = [], False, None
    for item in results:
        school = (item.get("life") or {}).get("school")
        if not school:
            continue
        zone_date = zone_date or school.get("zone_data_date")
        lines, grad = school_item_lines(item, header_year)
        if not lines:
            continue
        grad_any = grad_any or grad
        basis = school.get("basis_complex")
        body.append(f"- {item['name']}" + (f" ({basis} 기준)" if basis else ""))
        body += [line if line.startswith("  ") else f"  - {line}" for line in lines]
    if not body:
        return []
    sources = f"통학구역 자료 {zone_month(zone_date)}" if zone_month(zone_date) else "통학구역 자료"
    if header_year:
        sources += f" · 학교알리미 {header_year}년 공시"
    out = ["", f"## 학교 ({sources} 기준)", SCHOOL_HEAD, *body]
    if grad_any:
        out.append(GRAD_NOTE)
    return out


def school_points(item: dict) -> list[tuple[int, str]]:
    """확인할 점(주제 '아이')에 더하는 학교 항목. (순서값, 문구)."""
    school = (item.get("life") or {}).get("school") or {}
    plan = school.get("plan") or {}
    found: list[tuple[int, str]] = []
    elementary = school.get("elementary")
    if elementary:
        if elementary["status"] == "zone":
            listed = elementary["schools"]
            if plan.get("elem_facts"):
                for s in listed:
                    facts = s.get("facts") or {}
                    who = short_school(s["name"])
                    if facts.get("per_class") is not None and facts["per_class"] >= OVERCROWDED_PER_CLASS:
                        found.append((31, (f"{who}는 학급당 {facts['per_class']:.1f}명으로 과밀학급 기준"
                                           f"({OVERCROWDED_PER_CLASS}명)을 넘어요. 전입 때 다른 학교로 배정될 수 있는지 교육지원청에 확인하세요.")))
                    if facts.get("students") is not None and facts["students"] <= SMALL_SCHOOL_STUDENTS:
                        found.append((31, f"{who}는 전교생이 {facts['students']}명인 작은 학교예요. 통폐합 계획이 있는지 확인하세요."))
            near = elementary.get("nearest")
            measured = [s for s in listed if s.get("distance_m") is not None]
            if near and measured:
                zone_school = min(measured, key=lambda s: s["distance_m"])
                found.append((33, (f"가장 가까운 학교는 {short_school(near['name'])}({near['distance_m']:,}m)지만 통학구역은 "
                                   f"{short_school(zone_school['name'])}({zone_school['distance_m']:,}m)예요. 실제 통학로를 걸어 보세요.")))
            walks = [s for s in listed if s.get("walk_min") is not None]
            if walks:
                closest = min(walks, key=lambda s: s["walk_min"])
                if closest["walk_min"] >= FAR_WALK_MIN:
                    found.append((33, (f"통학구역 학교인 {short_school(closest['name'])}까지 직선거리로 걸어서 약 "
                                       f"{closest['walk_min']}분이에요. 통학 버스가 있는지 확인하세요.")))
            if elementary["varies"]:
                names = [short_school(s["name"]) for s in listed] + [short_school(n) for n in elementary["varies"]]
                joined = f"{names[0]}와 {names[1]}" if len(names) == 2 else "·".join(names)
                found.append((34, f"같은 동네 안에서도 단지에 따라 통학구역이 {joined}로 갈려요. 보려는 집의 주소로 확인하세요."))
        elif plan.get("elem_line") or plan.get("elem_facts"):
            found.append((37, NOT_FOUND_ZONE))
    middle = school.get("middle")
    if middle and (plan.get("middle_brief") or plan.get("middle_facts")):
        if middle["status"] == "zone":
            shown = middle["schools"]
            coedu = [(s.get("facts") or {}).get("coedu") for s in shown]
            if len(shown) >= 2 and all(coedu):
                together = sum(1 for c in coedu if c == "남녀공학")
                if together <= 1:
                    found.append((36, f"가까운 중학교 {len(shown)}곳 가운데 남녀공학은 {together}곳이에요."))
        else:
            found.append((37, NOT_FOUND_MIDDLE))
    return found


def basis_line(results: list[dict]) -> str | None:
    """'## 데이터 기준'에 더하는 줄. 통학구역 자료를 쓴 결과가 없으면 None."""
    infos = [(i.get("life") or {}).get("school") for i in results]
    infos = [x for x in infos if x]
    if not infos:
        return None
    line = f"- 통학구역·학교군: 한국교육시설안전원 학구도({zone_month(infos[0].get('zone_data_date')) or '기준일 미상'} 기준)."
    years = school_facts_years(results)
    if years:
        line += f" 학교 현황: 학교알리미(한국교육학술정보원) {max(years)}년 공시."
    return line


def school_brief(school: dict, compact: bool = False) -> str | None:
    """요약 동네 줄에 들어가는 학교 조각. 통학구역 학교 이름과 학급당 학생 수만 쓰고 순위·평가는 쓰지 않는다.
    compact면 학급당 학생 수와 '단지에 따라' 말을 뺀 이름만 쓴다(요약이 길어 줄일 때)."""
    plan = school.get("plan") or {}
    if plan.get("middle_line"):
        block = school.get("middle")
        if not block:
            return None
        if block["status"] == "zone" and block["schools"]:
            if block["count"] == 1:
                return f"중학구 {short_school(block['schools'][0]['name'])}"
            return f"중학교군 {block.get('zone_name') or ''} {block['count']}곳".replace("  ", " ")
        return None   # 통학구역을 못 찾았으면 직선거리로 가까운 학교를 대신 말하지 않는다
    if plan.get("elem_line"):
        block = school.get("elementary")
        if not block:
            return None
        if block["status"] != "zone" or not block["schools"]:
            return None   # 통학구역을 못 찾았으면 직선거리로 가까운 학교를 대신 말하지 않는다
        names = [short_school(s["name"]) for s in block["schools"]]
        text = f"통학구역 {'·'.join(names)} 공동" if block["joint"] else f"통학구역 {names[0]}"
        if compact:
            return text
        per_class = [f"{s['facts']['per_class']:.1f}" for s in block["schools"]
                     if (s.get("facts") or {}).get("per_class") is not None]
        if per_class:
            text += f"(학급당 {'·'.join(per_class)}명)"
        if block["varies"]:
            text += f", 단지에 따라 {'·'.join(short_school(n) for n in block['varies'])}"
        return text
    return None


def zone_basis_month(results: list[dict]) -> str | None:
    """통학구역 자료의 기준 월(2026.09). 통학구역 자료를 쓰지 않았으면 None."""
    for item in results:
        school = (item.get("life") or {}).get("school")
        if school:
            return zone_month(school.get("zone_data_date"))
    return None
