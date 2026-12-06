## 학원 수(입시·교과학원) 추가 계획 — HomeFit, RULES_VERSION 7 → 8 (Fable 설계, 2026-12)

### 확인한 현재 구조
- `PublicData.stores()` (`src/homefit/public_data.py`): 반경 500 m, TTL 7일, 행 전체를 `responses` 테이블에 저장. `fetch()`는 `numOfRows=1000` 고정, 최대 10쪽. 서버는 `PublicData(max_calls=300)`, 여유 판단은 `home_search.public_room()`.
- 생활 정보는 `results = pool[:top_k]`로 자른 뒤 `collect_life()`가 `item["coordinates"]`(대표 단지 1번)로 잰다. 순위는 `Searcher.sort_items` → `(not fits, tier_of, miss_score, rank_key)`.
- `school_focus`는 지금 순위에 안 쓰이고(`conditions.py` 설명 "순위 영향 없음"), 요약 학교 조각은 `brief.wants_school()`(가족 또는 school_focus).
- 학원은 지금 카카오 `AC5` 1 km(`life.py` `academy_1km`)로 세며 종류 구분이 없다.

### 검증 자료 (반경 1000 m, indsLclsCd=P1, 소분류 '입시·교과학원', 2026-12)
대치역 861, 중계 은행사거리 476, 목동역 436, 평촌 학원가 341, 수내역 224, 범어역 221, 잠실 학원가 218 | 신림역 89, 면목역 69, 부평역 53, 곤지암역 13, 삼동역 4.
학교 전입−전출(학교알리미 apiType 10)은 기각: 유명 학군지 중학교가 0 근처·음수(대청중 −0.4%, 수내중 −0.6%, 잠신중 −2.7%, 정화중 −1.5%), 일반 구 중앙값(관악 −0.35%, 중랑 −0.4%)과 구분 안 됨.

### 1. 측정 지점·반경·비용
- 지점: `item["coordinates"]`. 캐시 키용으로 소수 3자리 반올림.
- 반경 1000 m.
- 새 함수 `PublicData.academy_count(longitude, latitude)`:
  - 파라미터 `{cx, cy, radius: 1000, indsLclsCd: "P1", type: "json"}`, `indsSclsNm == "입시·교과학원"`만 세고 `bizesId`로 중복 제거.
  - 행을 저장하지 않고 파생 값만 캐시: namespace `"derived/academy_count/v1"`, 값 `{count, complete, retrieved_at}`.
  - TTL `ACADEMY_TTL = 30 * 86400` (env `HOMEFIT_ACADEMY_CACHE_SECONDS`), 실패 시 `get_stale` 값 사용, `Pending.once`로 동시 중복 방지.
  - 구현 전 실호출 1회로 확인: `indsSclsCd`(소분류 코드) 필터가 듣는지. 들으면 `numOfRows=1`로 `totalCount`만 읽는다. 코드 값은 P1 응답의 `indsSclsCd`에서 읽는다(추측 금지). 안 들으면 P1+필터 그대로.
- 언제 세는가
  - `school_focus is True`: 자르기 전 `pool`의 `fits` 동네 전부(`gather_limited(…, LIFE_PARALLEL)`). `public_room(public, n)`이 거짓이면 세지 않고 재정렬도 안 한다.
  - 그 밖에 `education_plan`에 `"academy"`가 있으면(신혼·가족): 최종 `results`만. 대신 카카오 `AC5` 호출을 없앤다.
  - 1인이고 school_focus 없음: 0회.
- 결과는 `item["_academy"]` → `life["academy_edu_1km"] = {status, count, complete, radius_m: 1000, retrieved_at, source_url: "https://www.data.go.kr/data/15012005/openapi.do", basis}` (풀에서 센 값 재사용).

### 2. 순위 (school_focus일 때만)
- `ACADEMY_BANDS = (200, 90)`; `academy_band(count)` → 0(≥200) / 1(≥90) / 2.
- `sort_items` 키: `(not fits, tier, band if fits else 0, miss_score, rank_key)`. 같은 묶음 안에서만 구간이 앞서고 구간 안은 기존 순. 거르기 없음.
- 풀의 fits 동네 중 하나라도 수를 못 얻으면(`complete=False` 포함) 재정렬 전체를 건너뛴다.
- 6개월 보강 뒤의 `sort_items(results)`도 같은 키를 쓰도록 band를 item에 저장.
- `RULES_VERSION = 8`.
- assumptions 문구:
  - 적용: `학군이 중요하다고 하셔서, 조건에 맞는 동네 안에서는 반경 1km 입시·교과학원이 200곳 이상인 동네, 90곳 이상인 동네, 그 밖의 순서로 두고 같은 구간에서는 통근이 짧은 순서로 정했어요.`
  - 미적용: `입시·교과학원 수를 확인하지 못한 동네가 있어 순서는 통근 기준 그대로예요.`

### 3. 표시 (`brief.py`, `report.py`)
- 동네 줄 조각 `academy_piece(item)`: 정상 `입시·교과학원 1km 안 476곳` / 일부만 받음 `입시·교과학원 1km 안 1,000곳 이상` / 실패 `입시·교과학원 수 확인 못 함`(school_focus일 때만).
- 주석 한 번 `academy_note()`: `학원 수는 대표 단지에서 반경 1km 안 입시·교과학원 등록 수예요(소상공인시장진흥공단 상가정보, 업종 등록 기준·실제 영업 여부 미확인). 같은 방법으로 잰 대치역 주변은 861곳, 신림역 주변은 89곳이었어요(2026-12 측정).`
  - 상수 `ACADEMY_REFERENCE = (("대치역", 861), ("신림역", 89))`, `ACADEMY_REFERENCE_MONTH = "2026-12"`.
- 줄이기: 조각은 school_focus면 level 4까지 유지, 아니면 기존 `with_life`와 함께 level 3에서 빠짐. 주석은 level 2에서 "같은 방법으로…" 문장 제거, level 3에서 전체 제거.
- 상세(`render_detail`)·보고서 생활 칸: `학원 1km`(카카오) 자리를 `입시·교과학원 1km N곳`으로 교체. `report.py`의 "1km 안에 학원이 없어요" 확인 항목은 새 필드 `count == 0`이고 verified일 때만.
- 금지어(명문·우수·좋은 학군·등급·점수·순위)는 조각·주석·assumptions 어디에도 없음.

### 4. 기존 가까운 학교 출력
- 통학구역(학구도) 학교는 유지(배정 사실). 요약 줄에는 `household == "가족"`일 때만(`wants_school`에서 school_focus 분기 제거).
- 직선거리 "가까운 ○○초 약 2분"은 요약·생활 칸에서 제거: `school_report.school_brief`의 `nearest_cell` 대체 분기, `report.life_text`의 `elementary`/`middle_school` 루프. 통학구역 자료가 없을 때의 카카오 `SC4` 호출(`life.py`)과 `nearest_school()`도 삭제. 상세의 통학구역 줄은 그대로.

### 5. 실패 처리·테스트·문서
- 실패: 비치명 `MapError`면 `status: "unverified"`, 수 없음, 재정렬 없음. `PUBLIC_CALL_BUDGET`도 같은 경로. 낡은 캐시를 쓰면 `stale: True`와 `retrieved_at`.
- `conditions.py` `school_focus` 설명(서술만): `학군·교육 중시 여부(선택). true면 조건에 맞는 동네 안의 순서에 반경 1km 입시·교과학원 수 구간이 반영되고 요약에 그 수가 표시됨`. `builder/conditions.schema.json` 재생성.
- 테스트: test_public_market.py(academy_count 필터·중복제거, 파생값만 캐시, 실패 시 stale, 좌표 반올림), test_home_pipeline.py(구간 정렬, tier·fit 넘지 않음, 실패 시 통근 순+문구, 1인 무호출, 가족은 표시 동네만+AC5 없음, 예산 부족 시 생략), test_brief.py(문구, level4 유지, 길이 한도, school_focus만이면 학교 조각 없음), test_schools.py 금지어 검사 확장, test_tool_text.py 통과.
- 문서: `builder/server_changes.md` 46장(근거 표, 전입−전출 기각, 순위 규칙, 호출 수, RULES_VERSION 8). 14장 + `schoolinfo.py` 주석 정정(apiType 22·64는 직위별/자격종별 교원 현황, `GRADUATE_SPEC` 예시의 "22" 삭제), `conditions.py`의 "진로 줄" 주석 수정. README·CLAUDE 환경변수 표에 `HOMEFIT_ACADEMY_CACHE_SECONDS`(2592000). `builder/school_quality_design.md`에 "학원 수로 대체" 한 줄.

### 남는 판단
- 구간 경계 200/90은 12곳 표본의 빈 구간. 표본을 늘려 바뀌면 RULES_VERSION을 올린다.
