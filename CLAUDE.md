# HomeFit MCP — 팀원 Claude용 작업 안내

이 저장소를 받은 Claude가 먼저 읽는 문서다. 사람용 소개는 [README.md](README.md), 문서 지도는 [docs/README.md](docs/README.md)에 있다.

## 무엇을 만드는가

- 2026 Be My Agent(카카오) 공모 출품작 **"HomeFit 동네와 집 추천"**의 MCP 서버다.
- 이용 대상은 세 집단 모두 핵심이다. 어느 한 집단에 맞춘 설계·문구·예시를 만들지 않는다.
  - 상경·이직 1인가구(학생 포함)
  - 신혼·예비부부
  - 이사하는 자녀 있는 가족
- 서울만이 아니라 전국(부산·대전·세종 등 지방)에서 동작해야 한다.
- 사용자는 자주 가는 곳(직장·학교·학원·본가 1~3곳), 예산, 가구를 대충 적는다.
- 서버가 하는 일:
  - 국토부 최근 3개월 **신규** 전월세 계약
  - Google 지정 도착 시각 대중교통 시간
  - 카카오·공공데이터 생활 인프라
  - 위 세 가지로 "어느 동네부터 볼지"를 정해 `report_markdown`으로 돌려준다.
- 현재 매물·호가를 보는 서비스가 아니다. 특정 단지·매물·중개소를 추천하지 않는다.
- 심사 기준: 문제정의 20, 실행완성도 30, 기획-실행일치 20, 실사용가치 20, 구성적절성 10.

## 하지 않는 것

- API 키를 코드·문서·채팅·커밋에 쓰지 않는다.
  - 키는 `.env`에만 둔다. `.env.example`에도 실제 값을 넣지 않는다.
  - 브라우저 입력칸에 키·토큰·비밀번호를 대신 입력하지 않는다. 사람이 직접 넣는다.
- 빌더의 **배포하기 / 릴리즈 / 마켓플레이스 등록**은 사람이 시간당 요금을 확인한 뒤에만 누른다.
- 커밋·푸시는 사람이 요청할 때만 한다.
- 스크래핑, 비공식 봇, 약관 위반 데이터 수집은 하지 않는다.
- 빌더 흐름을 API로 통째로 덮어쓰지 않는다(PUT/PATCH). 편집기 화면에서 고친다.

## 구조

```text
src/homefit/
  server.py        MCP 도구(search_homes[글 하나+끝 줄, focus], search_homes_text, check_place, get_server_info), HTTP·stdio 실행, 결과 캐시
  brief.py         에이전트 응답용 요약(render_summary)·동네 상세(render_detail)·다시 찾기 문장(resume_line)
  conditions.py    HomeConditions: 입력 검증·너그러운 정규화·기본값·가정 문구
  home_search.py   전체 파이프라인: 장소 찾기 → 후보 시군구 → 실거래 → 통근 → 순위·안 맞는 점
  market.py        신규 계약 정제·예산 판정(월세는 보증금 초과분 연 5% 환산, 보증금이 max(예산×2, 예산+500만) 넘으면 예산 밖)·동네 묶기
  report.py        report_markdown(표·가정·확인할 점·다시 쓸 양식) 생성
  life.py, local.py      생활 인프라(마트·역·소아과·학교·상권)
  schools.py       통학구역 찾기(school_zones.sqlite3를 읽기 전용으로 열어 점이 든 구역·학교를 계산, 외부 호출 없음)
  schoolinfo.py    학교알리미 공시 값(검색할 때 시군구 목록을 받아 7일 보관, 학구도 학교와 그 자리에서 이음)
  schoollink.py    학구도 학교 ↔ 학교알리미 학교 잇는 규칙(서버와 tools/data_check_schools.py --link가 같이 씀)
  school_report.py 보고서의 학교 부분(생활 칸, '## 학교' 절, 확인할 점, 데이터 기준)
  links.py         지도 바로가기 주소(네이버 부동산 필터 코드표, 카카오맵 자동차 길찾기). 주소만 만들고 호출하지 않음
  kakao.py, google_routes.py, public_data.py   외부 API 클라이언트
  cache.py, aio.py       공공데이터 SQLite 캐시, 동시 조회 도우미
  webui.py, web/         로컬 테스트 화면(127.0.0.1 전용)
tools/             자료 가공 스크립트(build_sigungu, warm_region_index, warm_rents[호출을 늘리므로 사람이 수동 실행], 학군: build_school_zones, data_check_schools, schoolinfo_columns, 선택: warm_school_facts)
builder/           빌더 쪽 지시문·양식·스키마·설계 문서 (builder/README.md 참고)
docs/              문서 지도 (기획서 docx는 저장소에 올리지 않음)
tests/             pytest (외부 API는 합성 응답으로 대체)
```

책임 분담은 이렇다.

- **LLM(빌더):** 자유 문장·양식을 조건 JSON으로 바꾸고, 한 줄 총평을 쓴다.
- **서버:** 그 밖의 모든 것을 한다. 검증, 기본값, 장소 재시도, 순위, 표, 확인할 점, 다시 쓸 양식까지 서버 몫이다.
- 숫자가 나오는 글은 서버만 만든다. LLM이 숫자를 새로 쓰지 않게 하는 것이 설계의 핵심이다.

## 실행과 테스트 (Windows PowerShell)

```powershell
.\start.ps1                    # .venv 만들고 의존성 설치 후 서버 실행 (http://127.0.0.1:8000/mcp)
.\start.ps1 -Mode test         # pytest
.\start.ps1 -Mode live-check   # 실제 API 소량 호출로 키·권한 확인
.\.venv\Scripts\python -m pytest -q
```

- 콘솔이 cp949라서 한글을 출력하는 스크립트는 `$env:PYTHONIOENCODING='utf-8'`을 먼저 설정한다.
- Bash heredoc으로 파이썬을 쓰면 `"\n"`이 실제 줄바꿈으로 바뀌어 코드가 깨진다. 스크립트는 파일로 쓴다.
- 필요한 키(`.env`): `KAKAO_REST_API_KEY`, `GOOGLE_PLACES_API_KEY`(Routes API용), `DATA_GO_KR_SERVICE_KEY`.
- 공공데이터포털은 서비스마다 활용신청이 따로 필요하다. 목록은 README에 있다.
- 주요 환경변수는 아래와 같다. 나머지는 `server.py`를 본다.

| 변수 | 쓰임 |
|---|---|
| `HOMEFIT_HOST`, `HOMEFIT_PORT` | 서버 주소 |
| `HOMEFIT_ALLOWED_HOSTS` | 외부(터널·도메인) Host 허용 목록 |
| `HOMEFIT_MCP_TOKEN` | 외부 접속 인증 |
| `HOMEFIT_HOSTED_BY_BUILDER=1` | 빌더 Git 소스 배포용 |
| `HOMEFIT_CACHE_PATH` | 공공데이터 캐시 위치 |
| `HOMEFIT_RECENT_RENT_CACHE_SECONDS` (86400), `HOMEFIT_OLD_RENT_CACHE_SECONDS` (2592000) | 최근 3개월 실거래 / 더 오래된 달 실거래 보관 시간 |
| `HOMEFIT_ACADEMY_CACHE_SECONDS` (2592000) | 반경 1km 입시·교과학원 수 보관 시간(학군 중시·신혼·가족일 때만 셈) |
| `HOMEFIT_RESULT_DISK_CACHE` (끔) | `1`이면 검색 결과를 디스크 캐시 파일에도 둠(재시작 뒤에도 focus 가능). 결과에 장소 이름이 들어 있어 기본은 끔 |
| `HOMEFIT_RESULT_CACHE_SECONDS`, `HOMEFIT_ROUTE_CACHE_SECONDS`, `HOMEFIT_KAKAO_CACHE_SECONDS` | 결과·경로·카카오 메모리 캐시 |
| `HOMEFIT_DISABLE_TOOLS` | 끌 도구 목록, 예: `check_place,get_server_info` |
| `HOMEFIT_TOOL_TIMEOUT` | 도구 실행 제한 시간 |
| `HOMEFIT_SUMMARY_LIMIT`, `HOMEFIT_SUMMARY_RAW_LIMIT`, `HOMEFIT_DETAIL_LIMIT` | search_homes 요약(보이는 글 2000자, 링크 주소 포함 원문 3200자)·focus 상세(기본 2500자)의 글자 수 상한 |
| `HOMEFIT_SUMMARY_TABLE=0` | 요약의 동네 비교를 표 대신 번호 목록으로 |
| `HOMEFIT_PLAIN_RESPONSE=1` | search_homes_text·check_place를 content 글 하나+끝 줄로 (search_homes는 늘 글 하나) |
| `SCHOOLINFO_API_KEY`, `HOMEFIT_SCHOOL_ZONES_PATH` | 학교알리미 키(없으면 학교 이름·구역만), 가공한 통학구역 자료 위치(없으면 가까운 학교 방식) |

로컬 서버를 빌더에 잇는 방법은 다음과 같다.

- 개발 중에는 Cloudflare 임시 터널을 쓴다(`cloudflared tunnel --url http://127.0.0.1:8000`).
- 이때 `HOMEFIT_ALLOWED_HOSTS`에 터널 도메인을 넣고 서버를 띄운다.
- 터널 주소는 실행할 때마다 바뀌므로 빌더 MCP 서버 설정도 함께 바꾼다.

## 빌더(builder.be-myagent.ai) 다루기

- 워크스페이스는 "HomeFit"이다.
  - 메인 Agent: "HomeFit 동네와 집 추천"
  - 실험 Agent: "HomeFit 실험"(고정 파이프 2안)
  - ID는 `builder/harness_design.md` 13장에 있다.
- 지금 흐름은 두 가지다. 상세는 `builder/harness_design.md`에 있다.
  - **1안:** 채팅 입력 → Agent(Sonnet) + 하네스(도구 2회, 180초) + 루프(Haiku 검토) + MCP `search_homes` → 출력
  - **2안:** 모델 A(조건 JSON) → `search_homes_text` 직접 호출 → 파서 → 모델 B(Haiku 총평) → 합치기 → 출력. 빌더의 결과 길이 제한을 푸는 중이다.
- 편집기 요령:
  - `form_input`만으로는 React 상태에 반영되지 않는다. 칸을 클릭한 뒤 `ctrl+End space BackSpace`를 눌러 변경을 등록하고 저장한다.
  - 저장 확인은 `fetch('/api/v1/agents/{id}')`로 하고, `data.nodes`의 `template` 값을 본다.
  - 도구 스키마는 MCP 서버에서 실시간으로 받는다. 서버를 바꾼 뒤 "MCP 서버 목록 새로고침"이 안 먹으면, 서버 선택을 비웠다가 다시 고른다.
  - 편집기 자동 저장이 켜져 있다. 실험은 메인 Agent가 아니라 실험 Agent에서 한다.
  - 구성요소 카탈로그는 `fetch('/api/v1/all')`로 본다. 전체 표는 `builder/harness_design.md`에 있다.
- Playground 마크다운은 한 문단에 `~`가 두 개 있으면 취소선으로 그린다. 표 밖 문장에서 범위를 쓸 때 주의한다.

## 서버를 바꿀 때 함께 바꿀 것

1. 관련 테스트를 추가하고 `pytest` 전체 통과를 확인한다.
2. 스키마가 바뀌었으면 `builder/conditions.schema.json`을 다시 만든다(`HomeConditions.model_json_schema()`).
3. `builder/server_changes.md`에 버전별 변경을 적는다. 응답 필드, 빌더 쪽에서 할 일까지 적는다.
4. 빌더 지시문(`builder/agent_system_prompt.txt`)과 실제 빌더 설정을 맞춘다.
5. 기획서 docx 새 버전을 만든다(저장소에는 올리지 않는다).
