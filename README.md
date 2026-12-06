# HomeFit MCP

출퇴근·통학 시간과 전월세 예산으로 "어느 동네부터 볼지"를 알려 주는 MCP 서버입니다. 서버 버전은 v0.5.3입니다.

- 팀원 Claude가 지킬 규칙은 [CLAUDE.md](CLAUDE.md)에 있습니다. 이 문서에는 옮겨 적지 않았습니다.
- 문서 지도는 [docs/README.md](docs/README.md)입니다.

## 1. 누구를 위한 서버인가

세 집단 모두 같은 비중으로 봅니다. 서울만이 아니라 전국에서 동작해야 합니다.

- 상경·이직하는 1인가구(학생 포함)
- 신혼·예비부부
- 이사하는 자녀 있는 가족

사용자는 자주 가는 곳(직장·학교·본가 등 1~3곳), 예산, 가구를 대충 적습니다. 서버는 아래를 합쳐 동네를 고릅니다.

- 국토부 최근 3개월 **신규** 전월세 계약
- Google 지정 도착 시각 대중교통 시간
- 카카오·공공데이터 생활 인프라

**현재 매물·호가·공실을 보는 서비스가 아닙니다.** 특정 단지나 매물, 중개소를 추천하지 않습니다.

## 2. 무엇을 돌려주나

검색 도구는 서버가 직접 만든 `report_markdown`을 돌려줍니다. 빌더 쪽 모델은 이 글을 그대로 내보내고 한 줄 총평만 붙입니다. 숫자는 서버만 씁니다.

보고서는 아래 순서입니다.

1. **이렇게 가정했어요**: 입력하지 않은 값에 쓴 기본값과, 고쳐 읽은 값.
2. **추천 동네 표**: 순위, 동네, 장소별 통근(통학) 시간, 최근 3개월 신규 계약 시세, 월 부담(기준 금리를 설정했을 때만), 대표 단지 주변 생활 정보, 안 맞는 점.
3. **조건을 바꾸면**: 통근 상한이나 예산을 얼마나 바꾸면 맞는 동네가 생기는지. 동네가 하나도 없으면 이유 힌트가 나옵니다.
4. **조건을 더 알려 주시면 더 정확해져요**: 빠진 정보와 다시 쓸 입력 양식.
5. **동네별 시세 예시와 매물 확인**: 대표 단지 예시와 네이버 부동산 지도 링크.
6. **동네 둘러볼 때 확인할 점**: 동네마다 최대 3개. 그 동네의 사실만 씁니다.
7. **데이터 기준**: 출처, 신규 계약 기간, 제외한 건수, 조사 범위.

알아 둘 것:

- 동네는 "대표 단지 하나가 통근과 예산 상한을 모두 지킬 때"만 맞는 동네입니다.
- 가격 칸은 **예산 안에 든 신규 계약의 중앙값**입니다. 근거가 되는 계약 수에 따라 `충분`·`참고`로 구분합니다.
- 월세 예산은 보증금이 예산을 넘은 만큼을 연 5%로 월세에 더해 비교합니다.
- 입주 자격이 필요한 임대(행복주택, 공무원임대 등)는 예산 판정과 시세에서 뺍니다.
- 장소에 끝나는 시각을 적으면 귀가 경로도 보여 줍니다.
- 응답의 `status`는 `ok`, `partial`, `error`, `declined` 중 하나입니다. 어느 경우든 `report_markdown`을 그대로 보여 주면 됩니다.
- "몇 곳이 맞는지"는 `fits_count`가 아니라 `solid_fits_count`로 셉니다.

필드와 오류 코드는 [builder/server_changes.md](builder/server_changes.md)에 있습니다.

## 3. 도구 목록

| 도구 | 입력 | 하는 일 |
|---|---|---|
| `search_homes` | `conditions` 객체, `focus`(선택) | 전체 검색. 에이전트가 도구로 부를 때 씁니다. 응답은 글 하나입니다(structured_content 없음): 요약(동네 비교 표, 동네별 한 줄, 조건을 바꾸면, 데이터 기준, 다시 찾기 문장)과 끝 줄 `(HomeFit 결과 끝 · 상태 … · 동네 N곳)`. `focus`에 동네 이름이나 순위 번호를 주면 같은 결과(캐시)에서 그 동네 하나의 상세를 돌려줍니다. |
| `search_homes_text` | `request`(조건 JSON을 쓴 글) | 같은 검색. 인자를 문자열 한 칸으로만 넘길 수 있는 연결용이고, 전체 보고서(`report_markdown`)가 들어 있는 객체를 돌려줍니다. `{"decline": "매매"}`나 `{"decline": "장소없음"}`을 받으면 검색 없이 안내만 돌려줍니다. |
| `search_homes_report` | `request`, `part`, `of` | `search_homes_text`와 같은 검색. 보고서 글만 돌려줍니다. 서버 설정에 따라 긴 보고서를 조각으로 나눕니다. |
| `check_place` | `place`, `conditions` | 동네·역 이름 하나가 속한 시군구만 다시 검색합니다. 특정 단지나 매물 확인이 아닙니다. |
| `get_server_info` | 없음 | 서버 버전, 데이터 제공처, 지원 범위. 외부 API를 쓰지 않습니다. |
| `echo_fill` | `chars`, `kind`, `items` | 진단용. `HOMEFIT_DEBUG_TOOLS=1`일 때만 등록됩니다. |

- 값이 틀려도 영어 오류 대신 한국어 보고서(`status: "error"`)가 옵니다.
- 같은 조건은 6시간 동안 같은 결과를 줍니다(`cached: true`).
- `HOMEFIT_DISABLE_TOOLS`에 적은 도구는 등록하지 않습니다. 빌더 배포에서는 `check_place,get_server_info`를 끄길 권합니다.

## 4. 빠른 시작 (Windows)

Python 3.11 이상이 필요합니다. 프로젝트 폴더에서 PowerShell로 실행합니다.

```powershell
.\start.ps1                    # .venv 만들고 의존성 설치 후 서버 실행
.\start.ps1 -Mode test         # 테스트
.\start.ps1 -Mode live-check   # 실제 API를 소량 호출해 키·권한 확인
```

- 로컬 주소는 http://127.0.0.1:8000/mcp, 상태 확인은 http://127.0.0.1:8000/health 입니다.
- 서버 종료는 실행한 터미널에서 Ctrl+C입니다.
- stdio 방식: `.\.venv\Scripts\python.exe -m homefit.server --transport stdio`
- 실행 정책 때문에 스크립트가 막히면 정책을 바꾸지 말고 직접 실행합니다.

```powershell
& "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe" -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m homefit.server
```

`live-check`는 키를 출력하지 않습니다. 키가 없거나 권한이 없으면 가짜 데이터로 채우지 않고 오류를 냅니다.

### 웹 테스트 화면

서버를 켜고 http://127.0.0.1:8000/ 를 엽니다.

1. 가구(1인·신혼·가족)를 고릅니다.
2. 직장·학교 등 장소, 통근 상한, 도착 시각, 예산, 면적, 찾을 지역을 입력합니다.
3. **조건에 맞는 집 찾기**를 누르면 실제 지도·공공데이터를 조회합니다.

- 예시 버튼은 입력만 채웁니다. 검색은 직접 눌러야 합니다.
- 이 화면은 이 컴퓨터(루프백)에서만 열립니다. API 키·MCP 토큰은 브라우저에 보내지 않고, 입력값도 브라우저에 저장하지 않습니다.

### 명령줄로 시험

서버가 켜져 있을 때 씁니다.

```powershell
python .\try_homefit.py                  # 판교·여의도 전세 예시
python .\try_homefit.py --single         # 강남 직장 1인 월세 예시
python .\try_homefit.py --status         # 서버 상태만 확인(외부 API 호출 없음)
python .\try_homefit.py .\examples\newlyweds.json   # 내가 고친 JSON으로 실행
```

- 예시 JSON은 `examples/`에 있습니다. 금액은 만원, 면적은 전용 ㎡입니다.
- 전체 JSON은 `--json`을 붙여 봅니다. 결과를 파일로 저장하지 않습니다.

## 5. 키와 공공데이터 활용신청

`.env`에 아래 세 값을 넣습니다. 코드·문서·채팅·커밋에는 키를 쓰지 않습니다.

```dotenv
KAKAO_REST_API_KEY=
GOOGLE_PLACES_API_KEY=
DATA_GO_KR_SERVICE_KEY=
```

- Google 키 이름은 `GOOGLE_PLACES_API_KEY`지만 실제로 쓰는 것은 **Google Routes API**입니다. 같은 GCP 프로젝트에서 Routes API와 결제·키 제한을 확인합니다. `GOOGLE_MAPS_API_KEY`도 대체 이름으로 읽습니다.
- 이 서버는 Google Places API나 Gemini API를 부르지 않습니다. `GEMINI_API_KEY`는 빌더의 모델 커넥터를 따로 연결할 때만 필요합니다.
- data.go.kr 키는 Encoding·Decoding 형태 모두 받습니다.

공공데이터포털은 **같은 키를 써도 서비스마다 활용신청이 따로 필요합니다.**

| 서비스 | 쓰임 | 안내 |
|---|---|---|
| 국토부 아파트 전월세 | 신규 계약 | [15126474](https://www.data.go.kr/data/15126474/openapi.do) |
| 국토부 오피스텔 전월세 | 신규 계약 | [15126475](https://www.data.go.kr/data/15126475/openapi.do) |
| 국토부 연립다세대 전월세 | 신규 계약 | [15126473](https://www.data.go.kr/data/15126473/openapi.do) |
| 국토부 단독·다가구 전월세 | 신규 계약 | [15126472](https://www.data.go.kr/data/15126472/openapi.do) |
| 국립중앙의료원 병의원 찾기 | 소아과·진료시간 | [15000736](https://www.data.go.kr/data/15000736/openapi.do) |
| 소상공인시장진흥공단 상가정보 | 주변 가게 수 | [15012005](https://www.data.go.kr/data/15012005/openapi.do) |

### 학군(통학구역) 자료와 학교알리미 키 (선택)

학교 항목은 아래 자료가 있을 때만 켜지고, 없으면 예전처럼 카카오로 가까운 학교를 찾아 보여 줍니다(오류 없음).

- **학교알리미 OpenAPI 인증키**: 학교알리미(schoolinfo.go.kr) 로그인 뒤 OpenAPI 메뉴에서 신청하고(무료, 호출 한도 없음), `.env`에 `SCHOOLINFO_API_KEY=`로 넣습니다. 출처 표시(보고서에 자동으로 들어감)가 조건입니다.
- **학구도 파일**: 공공데이터포털의 한국교육시설안전원 파일데이터(초등학교통학구역·중학교학교군·고등학교학교군·고등학교비평준화지역 SHP, 초중등학교위치·학교학구도연계정보 CSV)를 압축째 `data/raw/school_zones/`에 넣습니다. 활용신청은 필요 없습니다.
- 가공 명령 순서와 점검은 [builder/server_changes.md](builder/server_changes.md) 27장에 있습니다(`tools/build_school_zones.py` → `tools/data_check_schools.py`, 학교알리미는 서버가 검색할 때 받습니다).

## 6. 환경변수

| 이름 | 기본 | 뜻 |
|---|---|---|
| `HOMEFIT_HOST`, `HOMEFIT_PORT` | 127.0.0.1, 8000 | 서버 주소 |
| `HOMEFIT_ALLOWED_HOSTS` | (없음) | 외부 Host 허용 목록. 쉼표 구분, 스킴 없이 정확한 도메인 |
| `HOMEFIT_MCP_TOKEN` | (없음) | 외부 접속 인증값. 외부 주소로 열 때 24자 이상 필요 |
| `HOMEFIT_HOSTED_BY_BUILDER` | 끔 | `1`이면 빌더 Git 소스 배포용. Host 검사와 토큰 요구를 끕니다 |
| `HOMEFIT_CACHE_PATH` | `.cache/public.sqlite3` | 공공데이터 디스크 캐시 위치 |
| `HOMEFIT_RESULT_CACHE_SECONDS` | 21600 | 검색 결과 메모리 캐시. 0이면 끔 |
| `HOMEFIT_RECENT_RENT_CACHE_SECONDS` | 86400 | 최근 3개월 실거래 보관 시간. 늘리면 호출이 줄고 새 계약이 늦게 반영됨 |
| `HOMEFIT_OLD_RENT_CACHE_SECONDS` | 2592000 | 더 오래된 달 실거래 보관 시간 |
| `HOMEFIT_ACADEMY_CACHE_SECONDS` | 2592000 | 반경 1km 입시·교과학원 수(점마다 한 값) 보관 시간 |
| `HOMEFIT_RESULT_DISK_CACHE` | 끔 | `1`이면 검색 결과를 디스크에도 보관 |
| `HOMEFIT_ROUTE_CACHE_SECONDS` | 21600 | Google 경로 값 메모리 캐시. 0이면 끔 |
| `HOMEFIT_KAKAO_CACHE_SECONDS` | 21600 | 카카오 응답 메모리 캐시. 0이면 끔 |
| `HOMEFIT_TOOL_TIMEOUT` | 90 | 검색 한 번의 제한 시간(초) |
| `HOMEFIT_DISABLE_TOOLS` | (없음) | 등록하지 않을 도구. 예: `check_place,get_server_info` |
| `HOMEFIT_DEBUG_TOOLS` | 끔 | `1`이면 `echo_fill` 등록 |
| `HOMEFIT_BASE_RATE`, `HOMEFIT_BASE_RATE_SOURCE` | (없음) | 기준 금리(연 %)와 출처. 둘을 설정했을 때만 "월 부담" 열이 나옵니다 |
| `HOMEFIT_PIPE_LIMIT` | 0 | 보고서 한 조각의 최대 글자 수. 0이면 나누지 않음 |
| `HOMEFIT_PIPE_MODE` | items | 조각 전달 방식. `items`는 content 항목 여러 개, `parts`는 `part`/`of`로 여러 번 호출 |
| `HOMEFIT_PLAIN_RESPONSE` | 끔 | `1`이면 `search_homes_text`·`check_place`가 content만 돌려주고 끝에 보이는 상태 한 줄을 붙임(`search_homes`는 늘 글 하나) |
| `HOMEFIT_SUMMARY_LIMIT` | 2000 | `search_homes` 요약에서 화면에 보이는 최대 글자 수(링크 주소는 세지 않음). 넘으면 정해진 순서로 줄임 |
| `HOMEFIT_SUMMARY_RAW_LIMIT` | 3200 | 링크 주소까지 센 요약 원문의 최대 글자 수 |
| `HOMEFIT_DETAIL_LIMIT` | 2500 | `focus` 상세의 최대 글자 수 |
| `HOMEFIT_SUMMARY_TABLE` | 켬 | `0`이면 요약의 동네 비교를 표 대신 번호 목록으로 씀(좁은 화면에서 표가 넘칠 때) |
| `SCHOOLINFO_API_KEY` | (없음) | 학교알리미 인증키. 없으면 학교 이름·구역만 나옴(캐시에 남은 값은 씀) |
| `HOMEFIT_SCHOOL_ZONES_PATH` | `src/homefit/data/school_zones.sqlite3` | 가공한 통학구역 자료. 없으면 가까운 학교 방식으로 동작(로그에 경고) |

메모리 캐시는 서버를 다시 켜면 비워집니다. 사용자 장소가 들어 있어 디스크에는 쓰지 않습니다. `HOMEFIT_PIPE_*`와 `HOMEFIT_PLAIN_RESPONSE`는 빌더의 길이 제한 대응용이고, 측정 방법은 [builder/server_changes.md](builder/server_changes.md) 11장에 있습니다.

## 7. 빌더 연결

빌더(builder.be-myagent.ai)에서 쓰는 흐름은 두 가지입니다. 설계 근거와 적용 결과, Agent ID는 [builder/harness_design.md](builder/harness_design.md)에 있습니다.

- **1안**: 채팅 입력 → Agent(`search_homes`) + 하네스(도구 호출 2회, 180초) + 루프(Haiku 검토) → 출력. 모델이 보고서를 다시 쓰므로 루프로 지킵니다.
- **2안**: 모델 A(조건 JSON만 출력) → `search_homes_text` 직접 호출 → 파서 → 모델 B(한 줄 총평) → 합치기 → 출력. 보고서가 글자 그대로 나가는 구조입니다. 빌더가 도구 결과 길이를 제한해서 긴 보고서는 조각 전달(`HOMEFIT_PIPE_*`)로 풀려고 하는 중입니다.

빌더 쪽에서 바꿔야 할 것은 [builder/server_changes.md](builder/server_changes.md)의 "빌더에서 바꿀 것"에 모아 두었습니다. 파일 목록은 [builder/README.md](builder/README.md)입니다.

### Git 소스 배포

빌더 MCP Server 설정에 아래를 넣습니다.

- **환경 변수**: `HOMEFIT_HOSTED_BY_BUILDER=1`. 빌더가 컨테이너를 부를 때 쓰는 Host·인증 헤더가 문서에 없어서 Host 검사와 토큰 요구를 끕니다. `HOMEFIT_DISABLE_TOOLS`, `HOMEFIT_BASE_RATE`, `HOMEFIT_BASE_RATE_SOURCE`도 여기에 넣습니다.
- **시크릿**: `KAKAO_REST_API_KEY`, `GOOGLE_PLACES_API_KEY`, `DATA_GO_KR_SERVICE_KEY`.

`.env`와 실제 키는 Git 저장소나 Docker 이미지에 넣지 않습니다. 빌더의 **배포하기·릴리즈**는 사람이 시간당 요금을 확인한 뒤에만 누릅니다.

### 직접 띄운 서버를 잇기

- 로컬 주소로는 빌더가 접근할 수 없으므로 HTTPS로 열린 서버가 필요합니다. 개발 중에는 임시 터널을 씁니다. 주소가 매번 바뀌니 `HOMEFIT_ALLOWED_HOSTS`와 빌더 설정을 함께 고칩니다.
- Dockerfile은 포트 8000의 Streamable HTTP 서버를 실행합니다. 캐시 폴더에 볼륨을 붙여야 컨테이너를 다시 켜도 캐시가 남습니다.
- 외부 실행 예: `HOMEFIT_HOST=0.0.0.0`, `HOMEFIT_ALLOWED_HOSTS=실제서버도메인`, `HOMEFIT_MCP_TOKEN=24자이상의별도인증값`, 그리고 API 키 3개.
- 빌더의 외부 MCP 연결에는 MCP URL `https://실제서버도메인/mcp`, 인증 헤더 `Authorization: Bearer <HOMEFIT_MCP_TOKEN과 같은 값>`을 넣습니다.
- 토큰이 없는 MCP 요청은 401로 막고, 외부에서 들어온 로컬 테스트 화면 요청은 404로 막습니다.

## 8. 캐시와 예열

| 종류 | 기간 | 위치 |
|---|---|---|
| 공공 실거래 | 최근 3개월 1일, 그 전 30일(만료 뒤 14일은 다시 받기 실패 때만 씀) | 디스크 (`HOMEFIT_CACHE_PATH`) |
| 병의원·상가 | 7일 | 디스크 |
| 학교알리미 공시 값 | 검색할 때 받아 7일(시군구·학교급별) | 디스크 (`school_facts` 표) |
| 검색 결과, Google 경로 값, 카카오 응답 | 6시간 | 메모리 |

- 일부를 조회하지 못한 결과는 10분만 기억하고 다시 조회합니다. 오류는 저장하지 않습니다.
- 후보 지역은 `src/homefit/data/sigungu.json`(시군구 252곳의 좌표·면적·반경)에서 고르고, 시세 색인으로 순서를 정합니다. 색인은 검색이 실거래를 받을 때마다 저절로 채워지며 순서를 정하는 데만 씁니다.
- `python tools/warm_region_index.py --limit 60`: 색인을 미리 채웁니다. 공공 API 호출이 들므로 `--limit`으로 횟수를 막고 조금씩 돌립니다. `--dry-run`은 호출 없이 빈 개수만 셉니다. `--sido`, `--types`로 범위를 좁힐 수 있습니다.
- `python tools/build_sigungu.py`: `sigungu.json`을 다시 만듭니다. 카카오 주소 검색을 부르며 보통 한 번만 돌립니다. `--areas 파일.csv`로 실제 면적을 덮어쓸 수 있습니다. 면적 일부는 어림값입니다.
- `python tools/warm_school_facts.py`(선택): 학교알리미 공시 값(전교생·학급당 학생 수·돌봄교실)을 서버를 켜기 전에 미리 받아 둡니다(무료, 약 1,300회, 수 초). 서버가 검색할 때 알아서 받으므로 돌리지 않아도 됩니다. `--dry-run`으로 횟수만 셀 수 있습니다.
- `python tools/build_school_zones.py`: 학구도 원본 파일을 서버가 읽는 `school_zones.sqlite3`로 가공합니다(인터넷 호출 없음). 검사에 걸리면 기존 파일을 바꾸지 않습니다. `python tools/data_check_schools.py`로 결과를 점검합니다.
- 배포 뒤에는 대표 시나리오를 한 번 돌려 캐시를 채우고, 같은 조건을 다시 돌려 `cached`가 `true`인지 봅니다.

## 9. 한계

- 현재 매물·호가·공실·입주 가능 여부를 조회하지 않습니다. 가격은 신규 신고계약 기준이고 관리비는 뺐습니다. 계약 유형을 알 수 없는 자료는 제외합니다.
- **단독·다가구**는 전월세 자료에 전용면적(과 지번)이 없습니다. 1인가구는 크기로 거르지 않고 동네 시세에만 함께 넣습니다. 신혼·가족은 방 크기를 알 수 없어 예산 판단에서 뺍니다.
- **고시원·셰어하우스**는 쓰는 공공데이터에 없습니다.
- 통근은 실제로 잰 시간이 아니라, 기준 날짜(서버가 잡은 다음 평일, 공휴일은 확인하지 않음)와 지정 도착 시각의 Google 대중교통 **예상** 시간입니다. 자차 경로는 지원하지 않습니다.
- 모든 지역·단지를 빠짐없이 조사하지 않습니다. 조사 범위는 보고서 "데이터 기준"에 적힙니다. 찾을 지역(`region_queries`)을 직접 주면 응답이 빨라지고 결과가 안정됩니다.
- Google 경로 값은 6시간 메모리 캐시에 둡니다. 정책상 캐시가 곤란하면 `HOMEFIT_ROUTE_CACHE_SECONDS=0`으로 끕니다(정책: https://developers.google.com/maps/documentation/routes/policies). 끄면 예산·면적만 바꿔 다시 돌릴 때도 경로를 다시 부르므로 비용이 늘어납니다.
- 처음 돌리는 지역은 공공데이터 캐시가 비어 있어 오래 걸릴 수 있습니다. 검색 한 번의 제한 시간은 90초(`HOMEFIT_TOOL_TIMEOUT`)이며, 시간이 넘으면 `TOOL_TIMEOUT` 오류 보고서가 옵니다. 같은 조건으로 다시 실행하면 이미 받은 만큼은 캐시에서 나옵니다.
- 공공데이터 페이지 한도에 걸려 잘린 결과는 불완전한 자료로 표시합니다.
- 소아과는 같은 시군구 안만 보고, 진료시간을 주지 않은 곳은 미확인으로 둡니다. 초등학교 도보 시간은 직선거리 추정이고 실제 배정 학교가 아닙니다.
- 네이버 부동산 링크는 지도 검색 링크일 뿐이며 매물이 있는지는 확인하지 않습니다.
- 신고 정정, 경로 시간표, API 응답이 바뀌면 같은 조건이어도 결과가 달라질 수 있습니다.
- 장소 이름이 넓으면(예: "정부세종청사") 여러 지점이 찾아집니다. 건물명이나 도로명 주소, 지역 이름을 함께 적습니다.

## 10. 테스트

```powershell
.\start.ps1 -Mode test
.\.venv\Scripts\python -m pytest -q
```

- 테스트는 `tests/`에 있고 외부 API 응답은 합성 데이터로 대체합니다. 키 없이 돌아갑니다.
- 실제 API 연결은 `.\start.ps1 -Mode live-check`로 확인합니다. 소량의 실제 호출이 발생합니다.
- 서버를 바꾸면 테스트를 추가하고, `builder/server_changes.md`와 기획서 docx도 함께 고칩니다. 순서는 [CLAUDE.md](CLAUDE.md)에 있습니다.
