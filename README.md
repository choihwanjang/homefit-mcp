# HomeFit MCP — 출퇴근과 신규 전월세 계약 기반 단지 탐색


## 웹에서 직접 테스트

서버가 켜져 있으면 [HomeFit 테스트 화면](http://127.0.0.1:8000/)을 여세요.

1. 두 사람 또는 1인가구를 선택합니다.
2. 직장·통근 상한·도착 시각, 예산·면적·탐색 지역을 입력합니다.
3. **조건에 맞는 집 찾기**를 누릅니다. 실제 지도·공공데이터를 조회합니다.
4. 단지별 예상 통근, 신규 계약 가격, 생활 인프라와 **아깝게 놓친 후보**를 비교합니다.

**판교·여의도 예시**, **1인가구 예시** 버튼으로 테스트 조건을 불러올 수 있습니다. 예시 버튼은 입력만 채우며 검색은 직접 실행합니다.

웹 테스트 화면은 이 컴퓨터의 루프백 접속만 허용합니다. API 키·MCP 토큰은 브라우저에 보내지 않습니다. 입력값과 Google 경로 결과는 브라우저 저장소에 저장하지 않습니다.

`/health`는 서버 상태 확인용이고, 실제 입력 화면은 `/`입니다.

## 현재 구성

첨부된 home_agent_builder.md를 바탕으로 만든 Python MCP 서버입니다.
직장 1~2곳과 주거 조건을 받아 국토부의 최근 완료 3개월 신규 계약이 있는 단지를 찾고,
Google Routes의 지정 도착 시각 대중교통 예상시간으로 검증합니다.

MCP 도구는 3개입니다.

- search_homes(conditions): 지역 탐색 → 신규 실거래 정제 → 단지 주소 조회 → Google 행렬 → 인프라
- check_place(place, conditions): 보완 후보 지점의 시군구에서 같은 조건으로 다시 검증
- get_server_info(): 버전·지원 범위·키 설정 여부 확인. 키 값은 반환하지 않습니다.

현재 매물·호가·공실·입주 가능 여부를 조회하는 서버가 아닙니다.
가격은 신규 신고계약 기준이며 관리비는 포함하지 않습니다. 계약 유형 미상 자료는 제외합니다.

## 결과 형식 (report_markdown)

search_homes는 결과 표를 서버가 직접 만든 `report_markdown`을 함께 돌려줍니다.
빌더 에이전트는 이 마크다운을 글자 그대로 싣고 총평과 확인할 점만 덧붙입니다(`builder/agent_instructions.txt`).
그래서 같은 결과면 같은 표가 나오고, LLM이 숫자를 다시 쓰지 않습니다.

- 가격 칸은 **예산 안에 든 신규 계약의 중앙값**입니다. 예산 밖 계약은 섞지 않습니다.
- 월 부담 = 월세 + max(0, 보증금 − 모아 둔 돈) × 기준 금리 ÷ 12. 반올림은 마지막에 한 번, 사사오입입니다.
  `HOMEFIT_BASE_RATE`(연 %)와 `HOMEFIT_BASE_RATE_SOURCE`를 설정했을 때만 열이 나타납니다.
  모아 둔 돈(`assets_man`)이 없으면 보증금 전액을 대출로 보고, 그렇게 가정했다고 표시합니다.

## 필요한 키

.env 파일에 아래 세 값을 입력합니다. 코드·문서·채팅에 키를 붙여 넣지 않습니다.

```dotenv
KAKAO_REST_API_KEY=
GOOGLE_PLACES_API_KEY=
DATA_GO_KR_SERVICE_KEY=
```

Google 키 이름은 설계서와 같습니다. 실제 사용하는 서비스는 Google Routes API입니다.
같은 GCP 프로젝트에서 Routes API와 필요한 결제·키 제한 설정을 확인합니다.
GOOGLE_MAPS_API_KEY도 대체 환경변수로 지원합니다.
이 MCP 서버는 Google Places API나 Gemini API를 호출하지 않습니다.
GEMINI_API_KEY는 빌더의 모델 커넥터를 별도로 연결할 때만 필요합니다.

공공데이터포털에서는 같은 키를 사용해도 아래 서비스 각각의 활용신청이 필요합니다.

- 국토부 아파트 전월세: [공식 안내](https://www.data.go.kr/data/15126474/openapi.do)
- 국토부 오피스텔 전월세: [공식 안내](https://www.data.go.kr/data/15126475/openapi.do)
- 국토부 연립다세대 전월세: [공식 안내](https://www.data.go.kr/data/15126473/openapi.do)
- 국립중앙의료원 병의원 찾기: [공식 안내](https://www.data.go.kr/data/15000736/openapi.do)
- 소상공인시장진흥공단 상가정보: [공식 안내](https://www.data.go.kr/data/15012005/openapi.do)

data.go.kr 키는 Encoding/Decoding 형태를 모두 받을 수 있습니다. 코드가 unquote 후 한 번만 인코딩합니다.

## Windows 실행

서버가 이미 켜져 있을 때 실제 추천을 바로 시험하려면:

    python .\try_homefit.py

1인가구 월세 예시:
    python .\try_homefit.py --single

서버 상태만 확인(외부 API 호출 없음):
    python .\try_homefit.py --status

examples의 JSON 파일을 편집하고 경로를 지정하면 자신의 조건으로 실행할 수 있습니다.
    python .\try_homefit.py .\examples\pangyo-yeouido.json

금액은 만원, 면적은 전용 ㎡입니다. deposit_max_man=40000은 4억원입니다.
priority=favor:아내로 바꾸면 동일한 상한 안의 후보를 아내 통근 우선으로 정렬합니다.
전체 JSON을 확인하려면 명령 뒤에 --json을 붙입니다. 기본 실행은 결과를 파일에 저장하지 않습니다.

Python 3.11 이상이 필요합니다. 이 컴퓨터에서는 Python 3.13을 사용할 수 있습니다.
프로젝트 폴더에서 PowerShell로 실행합니다.

    .\start.ps1

스크립트가 프로젝트 전용 .venv에 의존성을 설치하고 서버를 시작합니다.
실행 정책으로 스크립트가 허용되지 않으면 정책을 변경하지 않고 다음 명령을 직접 실행할 수 있습니다.

    & "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe" -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -e ".[dev]"
    .\.venv\Scripts\python.exe -m homefit.server

로컬 주소: http://127.0.0.1:8000/mcp
상태 확인: http://127.0.0.1:8000/health
stdio 방식: .\.venv\Scripts\python.exe -m homefit.server --transport stdio
서버 종료: 실행한 터미널에서 Ctrl+C

테스트:
    .\start.ps1 -Mode test

실 API 연결 검사(소량의 실제 호출이 발생함):
    .\start.ps1 -Mode live-check

검사 스크립트는 키를 출력하지 않고 장소·지역 확인, Google 경로 원소 1개, 아파트 실거래 1개월을 확인합니다.
API 키가 없거나 권한이 없으면 명확한 오류를 반환하며 가짜 데이터로 대체하지 않습니다.

## 주요 파일

```text
src/homefit/server.py          MCP 도구 및 Streamable HTTP·stdio 실행
src/homefit/conditions.py      작업형 JSON 입력·기본값·가정·출근 날짜
src/homefit/home_search.py     전체 파이프라인·통과/near_miss/미확인 분류
src/homefit/market.py          신규 계약·면적·예산·이상치·단지별 중앙값
src/homefit/google_routes.py   Google 도착 시각 TRANSIT 행렬, 요청당 100원소 이하
src/homefit/local.py           카카오 법정동 코드·시설 카테고리
src/homefit/public_data.py     실거래·병의원·상권 API, XML/JSON, 페이지 처리
src/homefit/life.py            가족 조건별 생활 인프라·진료시간 미확인 구분
src/homefit/cache.py           공공데이터 SQLite 캐시
src/homefit/webui.py           로컬 웹 입력·결과 API와 요청 검증
src/homefit/web/               HTML·CSS·JavaScript 테스트 화면
builder/conditions.schema.json 조건 구조화 출력 스키마
builder/normalize_instructions.txt 1단계 조건 추출용 지시문
builder/agent_instructions.txt 도구 사용·최종 설명 지시문
builder/reference_spec.md      제공받은 설계서 원본 복사본(검증된 구현 명세와 구분)
examples/pangyo-yeouido.json    판교·여의도 전세 예시 조건
examples/single-officetel.json 강남 직장 1인 월세 예시 조건
```

## 빌더에 직접 띄울 때 (Git 소스 빌드)

빌더 MCP Server 설정의 **환경 변수**에 `HOMEFIT_HOSTED_BY_BUILDER=1`을 넣습니다.
빌더가 컨테이너를 부를 때 쓰는 Host·인증 헤더가 문서에 없어서, 이 값이 있으면 Host 검사와 토큰 요구를 끕니다.
**시크릿**에는 `KAKAO_REST_API_KEY`, `GOOGLE_PLACES_API_KEY`, `DATA_GO_KR_SERVICE_KEY`를 넣습니다.
월 부담 열이 필요하면 환경 변수에 `HOMEFIT_BASE_RATE`, `HOMEFIT_BASE_RATE_SOURCE`를 추가합니다.

## 빌더 연결

빌더에서 직접 도구를 호출하려면 로컬 주소가 아닌 접근 가능한 HTTPS 서버가 필요합니다.
Dockerfile은 포트 8000의 Streamable HTTP 서버를 실행하도록 준비되어 있습니다.
Docker 이미지 빌드, 비루트 사용자 캐시 생성, 컨테이너 기동과 MCP 도구 목록 조회를 확인했습니다.
인증 없는 MCP 요청은 401, 외부의 로컬 테스트 화면 요청은 404로 차단됩니다.

소스 저장소: https://github.com/choihwanjang/homefit-mcp (공개, main)
빌더 워크스페이스 HomeFit에 Git 소스 방식의 MCP 서버를 등록했습니다.
서버 ID: `5b9a7503-3ab9-4bf6-91f4-21f072a739ae`
현재 상태는 **배포 전**이며 릴리즈 제출·운영자 검수·배포·에이전트 도구 연결은 완료되지 않았습니다.
`.env`와 실제 API 키는 Git 저장소나 Docker 이미지에 포함하지 않습니다.

외부 서버 실행 환경:
    HOMEFIT_HOST=0.0.0.0
    HOMEFIT_PORT=8000
    HOMEFIT_ALLOWED_HOSTS=실제서버도메인
    HOMEFIT_MCP_TOKEN=24자이상의별도인증값
    위 3개 API 키도 환경변수/시크릿으로 지정

HOMEFIT_ALLOWED_HOSTS에는 URL 스킴 없이 정확한 도메인을 넣습니다. 와일드카드 전체 허용은 하지 않습니다.
외부 연결은 HTTPS를 종료하는 호스팅/프록시 뒤에서 사용합니다.
빌더의 리소스 → MCP Server → 외부 MCP 연결:
    MCP URL: https://실제서버도메인/mcp
    인증 헤더 이름: Authorization
    인증 헤더 값: Bearer <HOMEFIT_MCP_TOKEN과 같은 값>

플로우:
    사용자 입력 → 조건 구조화 LLM → 에이전트 + MCP 도구 → 결과 설명 → 출력
MCP 도구에는 search_homes와 check_place를 선택하고 에이전트 도구 입력에 연결합니다.
에이전트 도구 호출 상한은 3회로 시작합니다. Gemini 모델 커넥터는 별도 설정해야 합니다.
작업형 입력란 5개 구성과 마크다운·링크 렌더링은 실제 빌더 화면에서 추가 검증해야 합니다.

## 설계서에서 조정한 부분과 한계

- '실제/실측 출근 시간' 대신 지정 도착 시각의 Google 예상시간으로 표시합니다.
- 기본 지역 탐색은 전국 공통 역지오코딩 격자를 사용하지만 최대 8시군구입니다.
    지오코딩 대상은 최대 80단지, 경로 검증은 최대 40단지입니다. 모든 지역·단지를 빠짐없이 조사했다고 표현하지 않습니다.
    region_queries로 관심 지역을 명시하면 재현성과 응답 시간을 개선할 수 있습니다.

- 직선 km×2.2+15분은 안전한 하한이 아니므로 후보를 탈락시키는 기준으로 쓰지 않고, 경로 조회 순서에만 사용합니다.
- Google 행렬의 arrivalTime은 요청 전체에 적용되므로 두 사람의 도착 시각이 다르면 요청을 분리합니다.
- Google 경로 응답은 영속 캐시하지 않습니다. 설계서의 경로 6시간 캐시를 그대로 적용하지 않았습니다.
    정책: https://developers.google.com/maps/documentation/routes/policies

- 카카오 결과는 검색 요청 안에서만 재사용합니다. 공공 실거래는 30일, 병의원·상권은 7일 캐시합니다.
- 공공데이터 페이지 한도는 10,000행입니다. 잘린 결과는 complete=false로 표시합니다.
- 소아과는 동일 시군구 내 1km 기준이라 행정 경계 너머 병원을 놓칠 수 있습니다.
    진료시간 미제공은 미확인입니다. 상세 진료시간 보완은 검색당 최대 10건입니다.

- 초등 도보 시간은 직선거리÷67m/분의 추정치이고 실제 보행경로·배정 학교가 아닙니다.
- 야간 약국, 자차 경로, 단독다가구, 공공임대 모집공고는 아직 지원하지 않습니다.
- 네이버 부동산 링크는 검색 링크 형식만 생성하며 실제 열림·매물 존재는 미검증입니다.
- reference_spec.md의 특정 단지가 반드시 나온다는 예시나 실행 시간·비용 수치는 보장하지 않습니다.
    원자료와 경로가 같을 때 정렬은 같지만 신고 정정·시간표·API 응답 변화로 결과는 달라질 수 있습니다.

## 확인한 실행 결과

- 자동 테스트는 tests/에서 실행합니다. 외부 API 응답은 합성 데이터로 대체해 재현성을 검사합니다.
- 실제 카카오 장소·행정구역·시설 조회, Google 도착 시각 경로 행렬, 국토부 3개 주택 유형 API 연결을 확인했습니다.
- 판교·여의도 / 관악구 / 전세 4억 / 전용 55~62㎡ / 50분 조건으로 실제 신규 계약과 통근 검증이 성공했습니다.
- 강남 직장 1인 월세 오피스텔 조건에서도 실제 신규 계약과 통근 검증이 성공했습니다.
- 대전·세종 지역도 시군구·실거래·통근 조회가 동작했습니다. 일부 단지의 불명확한 지번은 미확인으로 구분됩니다.
- '정부세종청사'처럼 넓은 시설명은 여러 지점이 검색됩니다. 직장 query에 정확한 건물명이나 도로명 주소가 필요합니다.
- 로컬 HTTP MCP의 도구 목록과 search_homes 호출을 실제 소켓으로 확인했습니다.

로컬 웹에서 조건 입력·실제 검색·결과 카드 확인을 지원합니다. 외부 HTTPS 배포와 실제 빌더 플로우 연결·화면 검증은 아직 진행하지 않았습니다.
