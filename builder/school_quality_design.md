# 학군 실적 설계 — "학군 중요"일 때 동네 순서를 학교 공시 값으로 정하기

작성 2026-12-06. 대상 판: v0.8.0, `RULES_VERSION` 7 → 8.
이 문서만 보고 구현할 수 있게 함수·문구·규칙을 그대로 적었다. 코드와 다르면 코드를 먼저 읽고 이 문서의 뜻에 맞춘다.

## 0. 결론 먼저

1. **지금까지의 가정이 틀렸다.** 학교알리미 OpenAPI의 `apiType 22`는 "직위별 교원 현황", `64`는 "자격종별 교원 현황"이다(공식 출력값 파일로 확인). 졸업생 진로가 아니다. `schoolinfo.py` 머리말, `GRADUATE_SPEC` 주석, `server_changes.md` 14장의 "apiType 22·64" 설명과 `tests/test_schools.py`의 `"api_type": "22"` 예시를 모두 고친다.
2. **졸업생의 진로 현황은 `apiType 52`(공시번호 13-다)인데, 지금 OpenAPI로 받을 수 없다.** 목록에는 있으나 출력 열 명세가 비어 있고, 실제 호출은 2024·2025·2026년, 중·고, 3개 시군구 모두 "해당 시도 및 시군구에 데이터가 존재하지 않습니다"였다. 그래서 **열 뜻은 확인하지 못했다.** 받을 수 있게 되는 날 바로 켤 수 있게 자리(`OUTCOME_SPEC`)와 대조 절차(2-3)를 둔다.
3. **그래서 순서 규칙을 자료가 있는 만큼 단계로 쓴다.**
   - 진학 방식(`outcome`): 중학교군의 특목·자사고 진학 비율이 높은 순. 자료가 들어오면 자동으로 이 방식이 된다.
   - 전입 방식(`moves`): 진학 자료가 하나도 없을 때의 임시 방식. 중학교군의 전입−전출 학생 비율이 높은 순. `apiType 10`(전·출입 학생 수)은 공식 명세가 있고 실제로 받아진다(확인함). 실적이 아니라 "일부러 옮겨 오는 학교군인지"를 보는 수요 신호라는 점을 글에 밝힌다.
   - 없음(`none`): 둘 다 없으면 지금처럼 통근 순서이고, 그렇게 됐다고 한 줄로 알린다.
4. 학원 수(`academy_1km`)는 **보여 주기만 하고 순서에는 쓰지 않는다.** 카카오 학원 분류(AC5)는 성인 어학원·예체능·운전학원이 섞여 있어 학군 신호로 쓰기에 거칠고, 순서에 쓰려면 자르기 전 후보 전부에 카카오 호출이 더 든다.
5. 판정(맞음/보증금을 더 내면 맞음/참고/대안)은 그대로다. 바뀌는 것은 **맞는 동네 안의 순서**와 그 근거 숫자 표시뿐이다.

## 1. 확인한 사실 (2026-12-06, 공개 페이지와 실제 호출)

| # | 확인한 것 | 결과 | 근거 |
|---|---|---|---|
| 1 | `apiType 22`, `64`의 뜻 | 22 = 직위별 교원 현황(`COL_1` 교장 계 … `COL_S` 총계), 64 = 자격종별 교원 현황. 졸업생 진로 아님 | 공식 출력값 파일 https://www.schoolinfo.go.kr/download/OpenAPI_Output.xlsx (시트 "직위별 교원 현황(22)", "자격종별 교원 현황(64)") |
| 2 | 졸업생의 진로 현황의 `apiType` | `52`. 요청 인자는 다른 항목과 같다(`apiKey, apiType, pbanYr, sidoCode, sggCode, schulKndCode`) | https://www.schoolinfo.go.kr/ng/go/pnnggo_a01_l0.do (API 제공목록 → 학사/학생 → 졸업생의 진로 현황) |
| 3 | `apiType 52`의 출력 열 명세 | **없다.** 출력값 파일에 52 시트가 없고, 안내 화면의 출력값 표를 채우는 스크립트(`/js/new/dev/openApi.js`의 `setReturnData`)에 52 분기가 없으며, 공개용 데이터 화면 스크립트(`/js/new/dev/opendata.js`)의 52 분기는 주석 처리돼 있다 | 위 파일들 |
| 4 | `apiType 52` 실제 호출 | 7회 모두 `resultCode: fail`, "해당 시도 및 시군구에 데이터가 존재하지 않습니다"(2024·2025·2026 × 중·고 × 서울 강남구·세종·용인 기흥구). 2023은 "최근 3년동안의 데이터만 제공" | 실제 호출 |
| 5 | 공시 화면의 진로 구분(중학교) | 졸업자 = 진학자 + 취업자 + 대안교육기관진학(학력미인정) + 무직자 및 미상. 진학자 = 일반고 · 특성화고 · 특수목적고(과학고, 외고·국제고, 예고·체고, 마이스터고, 소계) · 자율고(자율형사립고, 자율형공립고, 소계) · 기타(외국인학교, 특수학교, 각종학교, **영재학교**, 국외 교육기관). 남·여·계 | 학교알리미 항목 설명(https://www.schoolinfo.go.kr/ng/go/pnnggo_a01_l2.do 페이지에 실린 13-다 설명), 세부 열은 학교알리미 표를 옮긴 지역 기사(https://www.localnaeil.com/News/View/650688/1)로 확인 |
| 6 | 공시 화면의 진로 구분(고등학교) | 졸업자 = 진학자(전문대학, 대학교, 국외진학) + 취업자 + 기타 | 같은 항목 설명 |
| 7 | 학교별 국가수준 학업성취도 | 공시 항목 목록에 "구) 국가학업성취도 평가에 관한 사항"으로만 남아 있고 사용 안 함, 자료기준일 2017학년도. 2017년부터 표집평가로 바뀌어 학교별 공시가 빠졌다 | 학교알리미 항목 목록(같은 페이지), https://www.index.go.kr/unify/idx-info.do?idxCd=1539 |
| 8 | 학교별 수능 성적 | 학교알리미 공시 항목 56개에 없다. 공식 공개 없음 | 학교알리미 항목 목록 |
| 9 | "교과별 학업성취 사항"(4-나) | 공시는 되지만 학교가 낸 시험의 성취도 분포라 학교끼리 비교할 수 없다. OpenAPI 목록에도 없다. **쓰지 않는다** | 항목 설명 |
| 10 | `apiType 10` 전·출입 학생 수 | 받아진다. `MVIN_SUM` 전입학생수(계), `MVT_SUM` 전출학생수(계), `STDNT_SUM` 전체학생수(계), `COL_311`∼`COL_332` 중등부 학년별 전입·전출, `DGHT_CRSE_SC_CODE` 주야과정. 2026년 공시는 2025학년도 한 해의 전입·전출이다 | OpenAPI_Output.xlsx 시트 "전·출입 및 학업중단 학생 수(10)", 실제 호출 1회(강남구 중학교 24곳, 예: 개원중 전입 47·전출 28·전체 940) |
| 11 | 다른 공식 경로 | 공공데이터포털의 학교알리미 파일데이터(15014351, 15153928)는 학교알리미 "공개용 데이터" 화면으로 이어지는데 거기도 52는 비어 있다. 경기도는 따로 `졸업생의 진로 현황(중과정, 중학교)` OpenAPI(15057746)를 두고 있으나 경기도만이고, 같은 묶음의 다른 자료에 "교육부 방침에 따라 갱신 중단" 문구가 있어 최신인지 확인이 필요하다. 에듀데이터서비스(EDSS)는 신청·심사를 거친다 | https://www.data.go.kr/data/15014351/fileData.do , https://www.data.go.kr/data/15057746/openapi.do |
| 12 | 호출 한도·이용 조건 | 요청제한횟수 "제한없음", 공공누리 출처표시(영리 이용·가공 가능) | API 제공목록 화면의 메타정보 |

해석: 교육부·KERIS가 졸업생 진로를 **대량 자료로는 지금 내주지 않는다**(학교별 화면 조회만 된다). 학교별 화면을 긁어 오는 것은 이 제품의 금지 사항(비공식 수집)이므로 하지 않는다.

## 2. 자료를 얻는 길과 켜는 절차

### 2-1. 지금 쓰는 것
- `apiType 10`(전·출입): 바로 쓴다(3장 지표 B).
- `apiType 52`(졸업생 진로): `OUTCOME_SPEC = None`으로 꺼 둔다. 꺼져 있으면 **호출 자체를 하지 않는다.**

### 2-2. 제품 책임자가 정할 일(코드 밖)
- KERIS(schoolinfo@keris.or.kr, 1544-0079 내선 2-1)에 "OpenAPI apiType 52 졸업생의 진로 현황이 목록에는 있는데 데이터가 없다. 제공 계획과 출력 항목 ID"를 문의한다.
- 경기도 OpenAPI(15057746)가 최신 연도까지 오는지 확인한다. 오면 경기도만이라도 `tools/`의 가져오기 스크립트로 같은 캐시에 넣을 수 있다(9장).

### 2-3. `OUTCOME_SPEC`을 채우는 대조 절차(52가 값을 주기 시작하면)
1. `.venv\Scripts\python tools\schoolinfo_columns.py --probe 52 --level 중 --region 11680` (호출 1회). "데이터가 존재하지 않습니다"면 아직이다. 멈춘다.
2. 먼저 공식 명세를 다시 본다: `OpenAPI_Output.xlsx`에 "졸업생의 진로 현황(52)" 시트가 생겼는지, API 제공목록 화면의 출력값 표가 채워졌는지. 생겼으면 그 항목명·항목 ID를 그대로 쓴다.
3. 명세가 여전히 없으면 값으로 맞춘다. 학교 두 곳을 쓴다: **개원중학교**(서울 강남구, `SCHUL_CODE` S010000698)와 같은 응답에서 과학고·자사고로 보이는 값이 0이 아닌 학교 한 곳(예: 대청중학교). 학교알리미(www.schoolinfo.go.kr) → 학교별 공시정보 → 학교 이름 검색 → 같은 공시연도 → 학생 현황 → **졸업생의 진로 현황** 표를 연다.
4. 표의 "계" 줄에서 아래 숫자를 읽어, 두 학교 **모두**에서 값이 같은 열을 그 뜻으로 정한다(한 학교만 맞으면 우연일 수 있다): 졸업자, 일반고, 특성화고, 과학고, 외고·국제고, 예고·체고, 마이스터고, 특수목적고 소계, 자율형사립고, 자율형공립고, 자율고 소계, 기타, 진학자 계, 취업자, 대안교육기관, 무직자 및 미상.
5. 검산: 두 학교 모두 `졸업자 = 진학자 계 + 취업자 + 대안교육기관 + 무직자 및 미상`, `진학자 계 = 일반고 + 특성화고 + 특수목적고 소계 + 자율고 소계 + 기타`가 성립해야 한다.
6. `OUTCOME_SPEC`을 채우고 `tests/test_schools.py`의 실물 대조 테스트(8장)에 두 학교의 실제 행을 고정 자료로 넣는다.
7. 고등학교(`schulKndCode 04`)는 같은 방법으로 졸업자, 전문대학, 대학교, 국외진학, 취업자, 기타를 맞춘다(5-4, 3단계 범위).

## 3. 지표 정의

상수(모두 `schools.py`):

```python
OUTCOME_YEARS = 3          # 진학: 최근 공시 3개 연도까지 합친다(OpenAPI가 주는 범위와 같다)
MIN_GRADUATES = 100        # 합친 졸업생이 이보다 적으면 비율을 내지 않는다(인원만 보여 주고 '참고')
MIN_COVERAGE = 0.5         # 학교군 학교 가운데 공시를 이은 학교 비율이 이보다 낮으면 값 없음으로 본다
MIN_MOVE_STUDENTS = 300    # 전입·전출: 합친 전교생이 이보다 적으면 비율을 내지 않는다
SCHOOL_RANK_POOL = 24      # 순서에 쓸 값을 구할 맞는 동네 수(통근 순 앞에서부터)
SCHOOL_RANK_REGIONS = 6    # 그때 학교알리미 목록을 받을 시군구 수 상한
INTERIM_MOVES = True       # 진학 자료가 전혀 없을 때 전입 방식으로 순서를 정할지(False면 통근 순 그대로)
```

### 3-1. 지표 A — 중학교군 특목·자사고 진학 (방식 `outcome`)
- 단위: 동네의 기준 단지(대표 단지 첫째)가 든 **중학교군**. 학교군의 **모든 중학교**(가까운 3곳이 아니라 전부)를 합친다. 배정 학교가 1곳인 중학구는 그 학교 값이 곧 학교군 값이다.
- 분자(`select`): 과학고 + 외고·국제고 + 자율형사립고 진학자 수.
  - 뺀 것과 이유: 예고·체고·마이스터고(학업 실적과 뜻이 다르다), 자율형공립고(선발하지 않는다), 영재학교(공시에서 '기타'에 섞여 따로 셀 수 없다).
- 분모: 졸업자 수(계).
- 합치는 법: `Σ 분자 ÷ Σ 분모` (학교 × 연도 전부). 학교별 비율의 평균이 아니다. 연도는 값이 있는 최근 공시 연도부터 `OUTCOME_YEARS`개까지.
- 열이 소계만 올 때(`OUTCOME_SPEC`에 세부 열이 없을 때): 분자를 `특수목적고 소계 + 자율고 소계`(`broad`)로 쓰고, **이름을 다르게** 쓴다 — "특목고·자율고 진학(예고·체고·마이스터고·자공고 포함)". 한 서버에서 두 정의를 섞지 않는다(`OUTCOME_SPEC`이 정한 하나만 쓴다).
- 쓸 수 있음(`usable`): 이은 학교 수 ÷ 학교군 학교 수 ≥ `MIN_COVERAGE` 이고 Σ분모 ≥ `MIN_GRADUATES`.
- 비율 표시: 소수 첫째 자리까지 반올림(`units.half_up`으로 0.1%p 단위 정수를 만든다: `pct10 = half_up(num * 1000 / den)`, 글은 `f"{pct10 / 10:.1f}%"`). **순서도 이 `pct10`으로 정한다**(보이는 숫자와 순서가 어긋나지 않게).
- 학생 수가 적을 때(Σ분모 < 100): 비율을 쓰지 않고 `3명/62명(참고)`로만 쓴다. 순서에서는 값 없는 동네와 같은 뒤 묶음이다.
- 공시가 없을 때(이은 학교가 절반 미만, 받지 못함, 학교군을 못 찾음): 값 없음. 표 칸은 `공시 없음`, 순서는 뒤 묶음.
- 일부 학교만 이었을 때(절반 이상, 전부는 아님): 값은 쓰되 상세에 `(4곳 가운데 3곳 공시)`를 붙인다.

### 3-2. 지표 B — 중학교군 전입−전출 (방식 `moves`, 임시)
- 단위·합치는 법은 A와 같다(학교군 전부, 합계끼리 나눈다). 연도는 가장 최근 공시 1개 연도.
- 값: `(Σ전입 − Σ전출) ÷ Σ전체학생수`. `net10 = half_up((in - out) * 1000 / students)`, 글은 `f"{net10 / 10:+.1f}%"`.
- 쓸 수 있음: 이은 학교 비율 ≥ `MIN_COVERAGE` 이고 Σ전체학생수 ≥ `MIN_MOVE_STUDENTS`.
- 한계(글에 밝힌다): 진학 실적이 아니다. 새 아파트 입주가 있던 해에는 크게 나온다.
- 한 학교에 주간·야간 줄이 따로 오면 `DGHT_CRSE_SC_CODE`가 `주간`이거나 빈 줄만 쓴다.

### 3-3. 지표 C — 학원 수
- 지금 값(`life["academy_1km"]`) 그대로 상세의 생활 줄에 보인다. 순서에 쓰지 않는다. 호출 변화 없음.
  - (2026-12 정정) 카카오 학원 수는 입시·교과학원 수(공공데이터 상가정보, `builder/academy_design.md`)로 대체했다. 순서에 쓰는 것은 그 수의 구간뿐이다.

### 3-4. 고등학교 지표 — 3단계(자료가 생긴 뒤, 표시만)
- 평준화 지역: 고교가 학교군 안 추첨·선지원 배정이라 동네와의 연결이 약하다. **보여 주지 않고 순서에도 쓰지 않는다.** 지금의 "평준화 지역이에요" 줄 그대로.
- 비평준화 지역(`high["status"] == "non_equalized"`)이고 `apiType 52` 고등학교 열이 확인된 뒤에만: 기준 단지에서 가까운 일반고 2곳의 `졸업생 N명 가운데 대학교(4년제) M명(P%)`을 상세에만 한 줄씩. 순서에는 쓰지 않는다(지원·선발이라 사는 동네가 학교를 정하지 않는다).
- 1·2단계 구현에는 넣지 않는다. 자리만 적어 둔다.

## 4. 순위 규칙

### 4-1. 어느 방식인지
정렬하려는 목록의 **맞는 동네(`fits`)** 만 보고 정한다.

```python
def school_mode(items) -> str:   # home_search.py
    fits = [d for d in items if d["fits"] and d.get("school_rank")]
    if any((d["school_rank"].get("outcome") or {}).get("usable") for d in fits):
        return "outcome"
    if INTERIM_MOVES and any((d["school_rank"].get("moves") or {}).get("usable") for d in fits):
        return "moves"
    return "none"
```

`school_focus`가 아니면 `school_rank`를 만들지 않으므로 늘 `none`이고, 순서는 지금과 한 글자도 다르지 않다.

### 4-2. 정렬 키

```python
def school_key(item, mode: str) -> tuple[int, int]:
    """(묶음, 값). 묶음 0 = 값이 있는 동네, 1 = 값 없음·참고. 값은 클수록 앞이라 음수로 둔다."""
    entry = (item.get("school_rank") or {}).get({"outcome": "outcome", "moves": "moves"}.get(mode, ""))
    if mode == "none" or not item["fits"]:
        return (0, 0)
    if not entry or not entry.get("usable"):
        return (1, 0)
    return (0, -(entry["pct10"] if mode == "outcome" else entry["net10"]))

def sort_items(self, items):
    c, mode = self.c, school_mode(items)
    band = (lambda d: 0) if all(w.hard_limit for w in c.workplaces) else (lambda d: rank_main(d["commute"], c) // 10)
    items.sort(key=lambda d: (not d["fits"], tier_of(d) if d["fits"] else 0,
                              band(d) if d["fits"] and mode != "none" else 0,
                              *school_key(d, mode),
                              round(d["miss_score"], 1), rank_key(d, c)))
    self.school_mode = mode
```

- 맨 앞 두 자리(맞음 여부, `tier_of`)는 그대로다. 근거가 충분한 맞는 동네 → 보증금을 더 내야 맞는 동네 → 계약이 적은 참고 묶음의 순서가 지켜지고, 학군 값은 **같은 묶음 안에서만** 순서를 바꾼다.
- 통근과 섞는 법: 통근 상한이 판정으로 보장되는 경우(모든 장소가 `hard_limit`) 학군 값이 통근보다 먼저다. 상한 없는 장소가 하나라도 있으면(주 2회 이하이고 상한을 말하지 않은 곳) 통근이 끝없이 멀어질 수 있으므로 **주 통근 값을 10분 띠로 먼저 나누고** 그 띠 안에서 학군 값을 본다.
- 동점(표시 값이 같음): 지금의 `rank_key`(통근 → 범위 끝 → 주 평균 → 값 → key)로 가른다.
- 값이 없는 동네(묶음 1): 값이 있는 동네 뒤에, 통근 순으로.
- 대안(맞지 않는 동네)은 지금 순서 그대로다(`miss_score` → `rank_key`).

### 4-3. 값을 언제 구하나 (자르기 전에)
지금은 학교 정보를 최종 `top_k`에만 붙인다(`collect_life`). 그대로 두면 통근 순 6등 밖의 동네는 학군 값이 좋아도 표에 못 든다. 그래서 `school_focus`일 때만 아래를 더한다.

```python
# home_search.py — Searcher 메서드
async def attach_school_rank(self, items):
    """school_focus일 때만. 맞는 동네 앞에서부터 SCHOOL_RANK_POOL곳에 item 키별 school_rank를 구해 self.school_ranks에 둔다."""
```

- 부르는 곳 두 군데: (1) `prov = evaluated()` 직후(2차 확대가 있으면 그 뒤의 `prov`에도) — 부른 뒤 `searcher.sort_items(prov)`를 한 번 더 해서 2단계에 보낼 동네(`prov[:stage2_n]`)를 학군 순서로 고른다. (2) `pool`이 정해진 뒤(`results = pool[:top_k]` 직전) — 기준 단지가 2단계에서 바뀌었을 수 있으니 `pool`의 맞는 동네에 다시 구하고 `sort_items(pool)`.
- `evaluate()`는 `self.school_ranks.get(dong["key"])`가 있으면 `item["school_rank"]`에 넣는다(다시 평가해도 값이 따라온다).
- 기준 점: `(item.get("_complex_points") or [{"longitude": item["coordinates"]["longitude"], "latitude": item["coordinates"]["latitude"]}])[0]` — `collect_life`가 통학구역을 찾는 점과 같아야 한다(코드에서 필드 이름 확인).
- 시군구 상한: 처음 보는 시군구가 `SCHOOL_RANK_REGIONS`를 넘으면 그 뒤 동네는 값 없음으로 둔다(이미 캐시에 있는 시군구는 세지 않는다).
- 실패는 예외로 올리지 않는다. 값 없음이 될 뿐이다(`SchoolInfo.region_rows`의 상태 규칙 그대로).
- 6개월 보강 뒤의 `sort_items(results)`와 마지막 순위 매김은 그대로 두면 된다(같은 키를 쓴다).
- `stats["ms"]`에 단계 이름 `school_rank`로 시간을 남긴다.

```python
# schools.py
async def rank_entry(db: ZoneDB, point: dict, region_code: str | None, info) -> dict | None:
    """기준 점의 중학교군 값. 중학교군을 못 찾으면 None.
    {"zone_id", "zone_name", "count"(학교군 학교 수), "covered"(공시를 이은 학교 수),
     "outcome": {"num", "den", "pct10", "years": [처음, 끝], "kind": "select"|"broad", "usable"} | None,
     "moves": {"in", "out", "students", "net10", "year", "usable"} | None,
     "state": "ok"|"failed"|"none"}"""

def zone_quality(members: list[dict]) -> dict:
    """순수 계산. members = 학교군 학교 entry 전부(facts가 붙은 것과 안 붙은 것). 3장의 규칙대로 outcome·moves를 만든다."""
```

- `rank_entry`는 `zones_at` → `zone_schools(zone_id, "중")` → `attach_facts(block, "중", region_code, info, db, 전부)` → `zone_quality` 순서다. 같은 학교군은 한 검색 안에서 한 번만 계산한다(`Searcher`에 `zone_id → entry` dict).
- `middle_block`도 바꾼다: `"schools"`(가까운 3곳)와 함께 `"members"`(전부, 같은 dict 객체)를 두고, `school_summary`는 `members` 전부에 `attach_facts`를 한다. 상세의 학교군 줄은 `item["school_rank"]`의 숫자를 쓰고 다시 계산하지 않는다(요약과 상세의 숫자가 늘 같다).

### 4-4. `RULES_VERSION`
`RULES_VERSION = 8`. 주석: "학군 중요일 때 맞는 동네 안 순서를 중학교군 공시 값으로". 결과 캐시 키에 들어가 옛 순서가 나가지 않는다.

## 5. 출력

`result`에 `"school_rank": {"mode": "outcome"|"moves"|"none", "years": [처음, 끝] | None, "kind": "select"|"broad"|None}`를 싣는다(`school_focus`가 아니면 키 자체가 없다). 글은 이 값과 `item["school_rank"]`만 읽는다.

### 5-1. 요약: 순서 설명 한 줄 (늘 남긴다)
`head_text` 다음, 알림(`notes_lines`) 다음, 첫 묶음 제목 앞에 한 줄. 줄이기 단계 0∼5 모두에서 지우지 않는다(순서의 이유이므로).

- `outcome`: `학군이 중요하다고 하셔서, 조건에 맞는 동네는 중학교군의 특목·자사고 진학 비율이 높은 순으로 놓았어요(학교알리미 2024∼2026년 공시 합계).`
- `outcome`이고 `kind == "broad"`: `…중학교군의 특목고·자율고 진학 비율이 높은 순으로 놓았어요(…).`
- `moves`: `학군이 중요하다고 하셔서, 조건에 맞는 동네는 중학교로 전학 오는 학생이 더 많은 학교군부터 놓았어요(학교알리미 2026년 공시). 졸업생 진학 현황은 학교알리미가 자료로 내주지 않아 순서에 쓰지 못했어요.`
- `none`: `학군이 중요하다고 하셨지만 학교 공시 값을 받지 못해 순서는 통근 기준 그대로예요.`
- 연도가 한 해뿐이면 `2026년 공시`, 여러 해면 `2024∼2026년 공시 합계`. 물결표는 지금 쓰는 `span()`/`sanitize_tilde` 규칙을 따른다.
- 맞는 동네가 0곳이면 이 줄을 내지 않는다.

### 5-2. 요약: 표에 칸 하나
`mode != "none"`일 때 `table_lines`에 넷째 칸을 더한다(모든 묶음의 표에, 값은 `item["school_rank"]`에서).

| 방식 | 칸 제목 | 값이 있을 때 | 참고(적음) | 없음 |
|---|---|---|---|---|
| `outcome`(`select`) | `특목·자사고 진학(중학교군)` | `3.9% (71/1,842명)` | `3/62명(참고)` | `공시 없음` |
| `outcome`(`broad`) | `특목고·자율고 진학(중학교군)` | 같음 | 같음 | 같음 |
| `moves` | `중학교 전입−전출(학교군)` | `+2.2% (전입 126·전출 64)` | `전입 12·전출 9(참고)` | `공시 없음` |

- 번호 목록 방식(`HOMEFIT_SUMMARY_TABLE=0`)에서는 줄 끝에 ` — 특목·자사고 3.9% (71/1,842명)` / ` — 전입−전출 +2.2% (전입 126·전출 64)`를 붙인다.
- 표 칸은 줄이기 단계 0∼5 모두에서 남긴다(단계 3부터 동네 줄의 생활·학교 조각이 빠져도 순서의 근거 숫자는 표에 남는다).
- 대안 묶음 표에도 칸을 둔다. 값을 구하지 않은 동네는 `—`.

### 5-3. 요약: 동네 줄과 학교 안내 문장
- 동네 줄(`bullet_line`)의 학교 조각은 지금 `school_brief` 그대로 두고, `school_rank`가 있으면 바로 뒤에 `구성중학군 3곳` 조각을 더한다(`school_brief`가 이미 중학교군을 말하는 경우 — `middle_line` — 에는 더하지 않는다). 숫자는 표에 있으므로 동네 줄에 다시 쓰지 않는다.
- 학교 안내 문장(`school_note`)은 `mode`에 따라 바꾼다. 단계 0∼2에서만 낸다(지금과 같다).
  - `outcome`: `특목·자사고 진학은 과학고·외고·국제고·자율형사립고에 간 졸업생 수를 학교군 중학교 전부로 합친 값이에요(예고·체고·마이스터고·영재학교 제외). 어느 중학교에 배정될지는 주소와 추첨에 따라 달라요. 계약 전에 집 주소로 확인하세요(schoolzone.emac.kr).`
  - `moves`: `전입−전출은 지난 학년도에 학교군 중학교로 전학 온 학생에서 나간 학생을 뺀 값이에요. 진학 실적이 아니고, 새 아파트 입주가 있으면 크게 나와요. 배정 학교는 계약 전에 집 주소로 확인하세요(schoolzone.emac.kr).`
  - `none`·학군 중요 아님: 지금 문장 그대로.
- 길이: 표 칸(한 줄에 20자 안팎 × 최대 8줄)과 순서 설명 한 줄(70∼110자), 안내 문장 차이(+40∼60자)로 보이는 글이 250∼350자 는다. 2,000자를 넘으면 지금의 줄이기 순서가 그대로 돈다. 새로 더한 것 가운데 줄이기에서 빠지는 것은 동네 줄 조각(단계 3)과 안내 문장(단계 3)뿐이고, 순서 설명 줄과 표 칸은 끝까지 남는다. `tests/test_brief.py`에 "학군 중요 + 8곳 + 긴 이름"으로 2,000자·3,200자 한도 테스트를 더한다.
- `다시 찾기:` 줄의 `학군 중요`는 그대로다.

출력 예(요약, 진학 방식):

```
**조건에 맞는 동네 5곳**

학군이 중요하다고 하셔서, 조건에 맞는 동네는 중학교군의 특목·자사고 진학 비율이 높은 순으로 놓았어요(학교알리미 2024∼2026년 공시 합계).

### 조건에 맞는 동네
| 동네 | 통근(엄마·아빠, 단지에 따라) | 전세 | 특목·자사고 진학(중학교군) |
|---|---|---|---|
| 1. 마북동 | 32∼45분 · 37∼43분 | 3억 7,295만∼4억 9,000만 | 3.9% (71/1,842명) |
| 2. 영덕동 | 38∼43분 · 33∼37분 | 5억 | 3.1% (66/2,130명) |
| 3. 신갈동 | 30∼42분 · 30∼37분 | 4억 9,000만 | 2.4% (38/1,580명) |
| 4. 중동 | 39∼43분 · 38∼42분 | 4억 5,000만 | 3/62명(참고) |
| 5. 상갈동 | 38∼45분 · 23∼30분 | 4억 5,000만 | 공시 없음 |
```

(숫자는 모양을 보이려는 예시다. 실제 값이 아니다.)

### 5-4. 상세와 전체 보고서 (`school_report.middle_lines`)
`plan["grad"]`가 켜진 경우(학군 중요이거나 아이 시기 중고등) 중학교 줄들 다음에 아래 순서로 낸다. 숫자는 `item["school_rank"]`(없으면 `zone_quality(middle["members"])`)에서.

1. 학교군 진학(값이 있을 때):
   `구성중학군 3곳 합계(2024∼2026년 공시): 졸업생 1,842명 가운데 과학고·외고·국제고 28명, 자율형사립고 43명으로 특목·자사고 진학 71명(3.9%). 일반고 1,650명, 특성화고 82명.`
   - 참고(적음): `…졸업생 62명 가운데 과학고·외고·국제고 1명, 자율형사립고 2명. 졸업생이 적어 비율은 내지 않았어요.`
   - 일부만: 문장 끝에 ` (3곳 가운데 2곳 공시)`.
   - `broad`: `…특수목적고 95명, 자율고 60명으로 특목고·자율고 진학 155명(8.4%).`
2. 가까운 중학교 2곳(학교군이 2곳 이상이고 그 학교에 값이 있을 때): `가까운 중학교: 구성중 23명/612명(3.8%) · 언동중 31명/640명(4.8%)` — 학교 하나의 합친 졸업생이 `MIN_GRADUATES` 미만이면 비율 없이 `3명/62명`.
3. 전입·전출(값이 있을 때, 방식과 무관하게 한 줄): `전입·전출(2026년 공시, 지난 학년도): 학교군 3곳에 전입 126명·전출 64명(전교생 2,867명).`
4. 값이 없을 때: `이 학교군의 졸업생 진학 공시는 받지 못했어요.`(받으려다 실패) / `졸업생 진학 현황은 학교알리미가 자료로 내주지 않아 싣지 못했어요.`(`OUTCOME_SPEC`이 꺼져 있음) — 둘 중 하나만, 학군 중요일 때만.
5. 고등학교 줄은 지금 그대로.

지금의 "학교별 졸업생 N명의 진학: 일반고 …" 줄(가까운 2곳, 인원만)은 위 1·2로 바꾼다(지운다).

상세 길이(2,500자)는 지금의 줄이기 순서 그대로 두고, 학교 줄은 줄이지 않는다.

### 5-5. 유의 문장(고쳐 쓴 `GRAD_NOTE`)
진학 줄(1 또는 2)이 하나라도 나오면 상세 끝·`## 학교` 절 끝에 한 번:

`졸업생 진학 인원은 학교가 학교알리미에 공시한 값이에요. 시험 성적이 아니라 어떤 고등학교로 갔는지를 센 것이고, 졸업생이 적은 학교는 한두 명 차이로 비율이 크게 달라져요. 자사고·특목고가 가까운 지역일수록 높게 나오는 점도 함께 보세요.`

전입·전출 줄만 나왔으면(`MOVES_NOTE`): `전입·전출은 지난 학년도 한 해의 전학 학생 수예요. 진학 실적이 아니고, 새 아파트 입주가 있던 해에는 크게 나와요.`

쓰지 않는 말: "명문", "상위", 등급·점수 이름, "교육 수준이 높다/낮다", "학군이 좋다/나쁘다". 서버는 공시 숫자와 그것으로 정한 순서만 말한다.

### 5-6. 그 밖의 글
- `## 데이터 기준`(`school_report.basis_line`)에 덧붙인다: ` 졸업생 진학·전입·전출: 학교알리미 공시를 중학교군 단위로 합침(순서에 쓴 값: 진학 비율|전입−전출 비율|없음).`
- `conditions.py`의 `school_focus` 설명을 바꾼다(동작 설명만): `"학군·교육 중시 여부(선택). true면 조건에 맞는 동네의 순서를 중학교군 공시 값(졸업생 진학 비율, 없으면 전입−전출 비율) 기준으로 정하고 그 값을 표에 함께 보여 줌"`. `builder/conditions.schema.json`을 다시 만든다. `tests/test_tool_text.py`를 돌린다.
- `school_report.py`·`schools.py` 머리말의 "학교 값은 동네 순위에 쓰지 않는다"를 "학군 중요일 때만 중학교군 공시 값으로 맞는 동네 안의 순서를 정한다. 등급·점수 이름은 붙이지 않는다"로 고친다.

## 6. `schoolinfo.py` 변경

```python
API_MOVES = "10"
APIS_BY_LEVEL = {"초": (API_BASIC, API_ELEMENTARY, API_CARE), "중": (API_BASIC, API_MIDDLE, API_MOVES)}

# 졸업생의 진로 현황(apiType 52). 열 뜻을 2-3 절차로 확인한 뒤 채운다. None이면 호출도 표시도 하지 않는다.
# 각 값은 더할 열 ID 목록. 세부 열(science·foreign·private_auto)이 없으면 그 키를 빼고 소계만 둔다(→ kind "broad").
#   {"api_type": "52", "total": [...], "general": [...], "specialized": [...],
#    "science": [...], "foreign": [...], "special_total": [...],
#    "private_auto": [...], "auto_total": [...], "other": [...]}
OUTCOME_SPEC: dict | None = None
```

- `GRADUATE_SPEC`·`graduate_payload`는 지우고 아래로 바꾼다.

```python
def moves_payload(row: dict) -> dict:
    """{"moves": {"in", "out", "students"}}. 셋 중 하나라도 없거나 students가 0이면 {}. 주간이 아닌 줄은 {}."""

def outcome_payload(row: dict, spec=None) -> dict:
    """한 학교·한 연도의 진학 값 {"total", "general", "specialized", "special_total", "auto_total", "other",
    ("science", "foreign", "private_auto")}. spec이 없으면 {}.
    안전장치: 필요한 열이 하나라도 비면 {} / 부분의 합(general+specialized+special_total+auto_total+other)이 total보다 크면 {}
    / 세부가 있을 때 science+foreign > special_total 이거나 private_auto > auto_total이면 {} (열 뜻을 잘못 짚은 것)."""
```

- 저장 모양: 학교 payload에 `"moves": {...}`, `"moves_year": 2026`, `"outcomes": {"2026": {...}, "2025": {...}}`. `schools.FACT_KEYS`에 `"moves"`, `"moves_year"`, `"outcomes"`를 더하고 `"graduates"`를 뺀다.
- `fetch_level`(중학교이고 `OUTCOME_SPEC`이 있을 때만): 올해·지난해·지지난해 가운데 **캐시에 아직 없는 연도만** 52를 부른다. 지난 연도의 공시는 바뀌지 않으므로 `refresh()`가 `facts_replace` 전에 옛 `facts_rows`를 읽어, 이번에 받지 않은 연도의 `outcomes`를 학교 코드로 이어 붙인다. 올해분은 7일마다 다시 받는다("공시되지 않은"이면 `UNPUBLISHED`에 하루 기억, 지금 규칙 그대로).
- "데이터가 존재하지 않" 응답은 지금처럼 빈 목록(`empty`)이다. 52가 빈 목록이면 `outcomes` 없이 저장된다.
- 머리말의 항목 설명을 고친다: `apiType 10 전·출입 학생 수 MVIN_SUM·MVT_SUM·STDNT_SUM`, `apiType 52 졸업생의 진로 현황(2026-12 현재 데이터 없음, 열 명세 없음)`, 그리고 22·64가 교원 현황이라는 사실.
- `tools/schoolinfo_columns.py`의 설명 글에서 "22"를 "52"로, `--level`에 `고`를 쓸 수 있게(`LEVEL_CODES`에 `"고": "04"`를 더하되 `APIS_BY_LEVEL`에는 넣지 않는다 — 조사용).

## 7. 외부 호출과 비용

| 경우 | 지금 | 바뀐 뒤 |
|---|---|---|
| 학군 중요 아님, 캐시 따뜻함 | 학교알리미 0회 | 0회 |
| 학군 중요 아님, 시군구 하나가 처음(중학교) | 2회(기본정보, 학교 현황) | 3회(+전·출입). 7일에 한 번 |
| 학군 중요, 캐시 따뜻함 | 0회 | 0회(통학구역 계산과 sqlite 읽기만) |
| 학군 중요, 처음 | 최종 동네의 시군구 × 2회 | 후보 시군구(최대 6곳) × 3회 = 최대 18회. `OUTCOME_SPEC`이 켜지면 처음 한 번만 시군구마다 +3회(3개 연도), 그 뒤로는 7일에 +1회(올해분) |
| 카카오·구글·실거래 | — | 변화 없음(학원 수는 지금처럼 최종 동네만) |

- 시군구마다 항목을 동시에 부르고 전체 4초 제한(`LEVEL_TIMEOUT`), 연속 실패 차단(`BREAKER`)은 그대로다. 학군 순서를 위해 기다리는 시간은 처음일 때 최대 4초쯤, 그 뒤 0에 가깝다.
- 학교알리미는 요청 제한이 없고 무료다. 돈이 드는 호출(구글 경로)은 늘지 않는다. 다만 2단계에 보낼 동네가 학군 순서로 바뀌므로 **경로 조회 수는 같고 대상만 달라진다.**
- 더 줄이고 싶으면 `tools/warm_school_facts.py`로 자주 찾는 시군구를 미리 받아 둔다(선택, 사람이 실행).
- 호출 예산(`max_calls=120`)은 충분하다(최악 6곳 × 6회 = 36회).

## 8. 테스트 (`tests/test_schools.py`, `tests/test_brief.py`, `tests/test_home_pipeline.py`)

지표·자료
- `test_api_22_and_64_are_teacher_items_not_graduates`: `OUTCOME_SPEC is None`이면 52를 부르지 않는다(가짜 transport가 받은 `apiType` 목록에 52·22·64가 없다). 예전 `test_graduate_columns_are_off_until_their_meaning_is_known`을 이것과 아래 둘로 바꾼다.
- `test_outcome_payload_guards`: 열이 비면 `{}`, 부분 합 > 졸업자면 `{}`, 과학고+외고 > 특목 소계면 `{}`, 정상 행은 값 그대로.
- `test_moves_payload`: `MVIN_SUM 47, MVT_SUM 28, STDNT_SUM 940` → `{"in": 47, "out": 28, "students": 940}`; 야간 줄·0명·빈 값은 `{}`.
- `test_zone_quality_pools_sums_not_averages`: 학교 A 10/100, 학교 B 0/300 → 10/400 = 2.5%(평균 5.0%가 아님).
- `test_zone_quality_small_sample_has_no_ratio`: Σ졸업생 62 → `usable False`, `pct10` 없음.
- `test_zone_quality_needs_half_coverage`: 4곳 가운데 1곳만 공시 → 값 없음. 2곳 → 값 있음, `covered 2`.
- `test_zone_quality_uses_up_to_three_years`: 4개 연도가 있어도 최근 3개만, `years`가 [처음, 끝].
- `test_broad_and_select_are_named_differently`: 세부 열이 없는 spec → `kind "broad"`, 글에 "특목고·자율고 진학".
- `test_past_year_outcomes_are_carried_over_not_refetched`: 캐시에 2025·2024가 있으면 52는 올해 한 번만 부르고, 저장 뒤에도 세 해가 다 있다.
- `test_outcome_fetch_failure_never_raises`: 52가 시간 초과여도 `region_rows`는 상태로만 알리고 다른 값(학생 수)은 남는다.

순위
- `test_school_focus_off_keeps_order_identical`: 같은 입력에서 `school_focus` 없음 → 순서·글이 v0.7.0 고정 결과와 같다(`school_rank` 키 없음).
- `test_outcome_mode_orders_fits_by_displayed_ratio`: 맞는 동네 셋(3.9%, 3.1%, 값 없음) → 그 순서. 통근이 더 짧은 동네가 뒤로 가도 된다.
- `test_equal_displayed_ratio_falls_back_to_commute`: 3.94%와 3.86%(둘 다 3.9%) → 통근 순.
- `test_tiers_stay_ahead_of_school_value`: 보증금을 더 내야 맞는 동네가 진학 비율이 가장 높아도 조건에 맞는 동네 뒤.
- `test_alternatives_ignore_school_value`: 대안 묶음 순서는 그대로.
- `test_moves_mode_only_when_no_outcome_anywhere`: 진학 값이 하나라도 있으면 `outcome`, 전혀 없고 전입 값이 있으면 `moves`, `INTERIM_MOVES=False`면 `none`.
- `test_soft_limit_place_bands_commute_first`: 상한 없는 장소가 있으면 10분 띠가 먼저.
- `test_school_rank_is_computed_before_the_cut`: 통근 순 7등인 맞는 동네가 진학 비율 1등이면 최종 5곳에 든다(`SCHOOL_RANK_POOL` 안).
- `test_school_rank_region_cap`: 처음 보는 시군구가 7곳이면 일곱째는 값 없음, 호출 수는 6곳 몫.
- `test_rules_version_is_8`.

출력
- `test_summary_has_order_reason_line_for_each_mode`: 세 방식의 문장이 5-1과 글자까지 같다. 맞는 동네 0곳이면 없다.
- `test_summary_table_has_school_column_only_in_focus_mode`: 칸 제목·값 모양(`3.9% (71/1,842명)`, `3/62명(참고)`, `공시 없음`), 학군 중요가 아니면 칸 없음.
- `test_summary_order_matches_shown_numbers`: 표의 비율이 위에서 아래로 내려가기만 한다(값 없는 줄은 맨 아래).
- `test_summary_within_limits_with_school_column`: 8곳 + 긴 동네 이름에서 보이는 글 ≤ 2,000, 원문 ≤ 3,200, 순서 설명 줄과 표 칸이 남아 있다.
- `test_detail_zone_line_and_notice`: 5-4의 1·2·3 줄, `GRAD_NOTE` 한 번, "교육 수준" 글자가 없다.
- `test_no_grade_words`: 요약·상세·전체 보고서에 "명문", "상위권", "등급", "점수", "학군이 좋" 없음.
- `test_numbers_are_identical_in_summary_and_detail`: 같은 동네의 71/1,842가 두 글에서 같다.
- `tests/test_tool_text.py` 통과(`school_focus` 설명이 동작 설명뿐인지).

## 9. 구현 순서

1. **글과 주석 바로잡기**: 22·64 설명, `school_focus` 설명, 머리말 문장. `GRADUATE_SPEC` → `OUTCOME_SPEC`(None), `outcome_payload`, 관련 테스트 교체.
2. **전·출입 받기**: `API_MOVES`, `moves_payload`, `FACT_KEYS`, 캐시 payload. 실제 호출로 한 시군구 확인(1회).
3. **학교군 합치기**: `middle_block`의 `members`, `zone_quality`, `rank_entry`. 순수 계산 테스트 먼저.
4. **순서**: `attach_school_rank`, `school_mode`, `school_key`, `sort_items`, `RULES_VERSION = 8`, `result["school_rank"]`.
5. **출력**: 순서 설명 줄, 표 칸, 안내 문장, 상세 줄, `GRAD_NOTE`·`MOVES_NOTE`, 데이터 기준 줄.
6. **문서**: `builder/server_changes.md`에 새 장(바뀐 것, 외부 호출 변화, 설계와 다르게 한 것), `CLAUDE.md`의 schools·schoolinfo·school_report 설명, `conditions.schema.json`, 기획서 새 판.
7. **실측**: 가족·학군 조건(예: 엄마 판교역·아빠 수원역, 전세 5억, 초등 자녀, 학군 중요)으로 한 번 돌려 방식이 `moves`로 나오는지, 표 숫자와 학교알리미 화면의 전입·전출이 맞는지 학교 한 곳을 눈으로 대조한다.
8. (자료가 생기면) 2-3 절차로 `OUTCOME_SPEC`을 채운다. 코드 변경 없이 방식이 `outcome`으로 바뀐다.

자료가 파일로만 구해질 때(경기도 OpenAPI, EDSS 등): `tools/import_school_outcomes.py`를 따로 만들어 원본을 `outcome_payload`와 같은 모양으로 바꿔 캐시의 그 학교 payload `outcomes`에 넣는다(학교 잇기는 `schoollink.match`). 서버 코드는 그대로다. 원본 열 이름을 확인한 뒤에 만든다(지금은 만들지 않는다).

## 10. 하지 말 것

- 학교알리미 학교별 화면이나 사설 순위 사이트를 긁어 오지 않는다. 화면 스크립트에 들어 있는 사이트 내부용 키로 `/openData.do`를 부르지 않는다.
- 열 뜻을 추측해 `OUTCOME_SPEC`을 채우지 않는다. 2-3의 두 학교 대조와 검산을 거친다.
- 학업성취도·수능·"교과별 학업성취 사항"을 쓰지 않는다.
- "명문", 등급, 점수, 별점, "학군이 좋다" 같은 평가 말을 만들지 않는다. 숫자와 순서의 이유만 쓴다.
- 학군 값으로 판정(맞음/대안)을 바꾸지 않는다. 묶음(tier) 순서도 넘지 않는다.
- 학군 중요가 아닐 때 순서·글·호출을 바꾸지 않는다(전·출입 1회 추가 수신만 예외).
- 학원 수를 순서에 쓰지 않는다. 학원 수 때문에 카카오 호출을 늘리지 않는다.
- 학교별 비율을 평균하지 않는다(합계끼리 나눈다). 가까운 학교 한 곳의 값으로 학교군을 대신하지 않는다.
- 졸업생이 적은 학교군에 비율을 붙이지 않는다.
- 평준화 지역에서 고등학교 값으로 동네를 가르지 않는다.
- 도구 설명·스키마에 지시문, 환경변수·키 이름을 쓰지 않는다. 키 값을 로그·문서·테스트에 남기지 않는다.
- 숫자 글을 에이전트가 만들게 하지 않는다(서버가 만든 문장만).

## 11. 불확실한 점

1. **`apiType 52`가 언제 값을 주는지 모른다.** 목록에만 있고 비어 있다. 교육부 방침으로 대량 제공을 막아 둔 것일 수 있다(경기도 자료의 "갱신 중단" 문구). 그러면 진학 방식은 켜지지 않고 전입 방식이 계속 쓰인다.
2. **전입 방식으로 순서를 바꾸는 것이 옳은지는 제품 책임자가 정해야 한다.** 공식 값이고 받아지지만 실적이 아니라 수요 신호이고 신축 입주에 흔들린다. 원하지 않으면 `INTERIM_MOVES = False`(순서는 통근 그대로, 숫자만 상세에 표시).
3. 진학 지표는 자사고·특목고가 가까운 지역에 유리하다. 한 번의 검색은 대개 같은 생활권 안이라 영향이 작지만, 멀리 떨어진 지역끼리의 비교에는 약하다. 유의 문장으로만 알린다.
4. 영재학교 진학은 공시에서 '기타'에 섞여 셀 수 없다.
5. 학교군 안 배정 방식(추첨·선지원·근거리)은 교육지원청마다 달라 자료가 없다. 학교군 합계와 가까운 2곳을 함께 보여 주는 것으로 대신한다.
6. `apiType 10`의 2026년 공시가 "2025학년도 한 해"라는 것은 항목 설명으로 확인했으나, 학교알리미 화면 숫자와의 대조는 구현 7단계에서 한 곳 해야 한다.
7. 중학교군이 여러 시군구에 걸친 경우 `SCHOOL_RANK_REGIONS` 상한 때문에 일부 학교를 못 이어 `covered`가 줄 수 있다(절반 미만이면 값 없음).
