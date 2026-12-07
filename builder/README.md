# builder/ — 빌더 쪽 파일

빌더(builder.be-myagent.ai)에 넣는 글과, 흐름·서버 변경을 정한 설계 문서를 모아 둔 곳이다.

## 빌더에 실제로 들어가는 것

| 파일 | 넣는 곳 | 메모 |
|---|---|---|
| `agent_system_prompt.txt` | 메인 Agent(1안)의 Agent 노드 지시문 | 빌더에 저장된 값과 같게 유지한다. 바꾸면 빌더에도 넣는다 |
| `intent_priority_addendum.txt` | Agent 지시문 끝에 추가 | v0.8.0 요구 구분·추천 우선순위. 위 전체 지시문에도 포함 |
| `harness_rules.txt` | 에이전트 하네스 운영 규칙 | 기존 운영 규칙에 `harness_priority_addendum.txt`를 덧붙인 전체본 |
| `output_priority_addendum.txt` | Agent의 출력 형식 지시문 끝에 추가 | 기존 출력 형식에 새 우선순위·미확인 요구 보존 규칙을 덧붙인다 |
| `input_template.txt` | 사용자 안내(입력 양식) | 한 줄에 한 항목. 서버 보고서 끝의 '다시 쓸 양식'과 같은 형식이다 |
| `conditions.schema.json` | 2안 모델 A 지시문 아래에 붙이는 조건 스키마 | `HomeConditions.model_json_schema()`로 만든다. 손으로 고치지 않는다 |

## 설계·변경 기록 (읽는 순서)

1. `harness_design.md`
   - 빌더 구성요소 전체 조사(카탈로그 표)와 흐름 설계를 담았다. 1안은 Agent + 하네스 + 루프, 2안은 고정 파이프다.
   - 서버 코드 검토도 들어 있다.
   - 13장 "적용 결과"에 빌더에 실제로 넣은 값, Agent ID, Playground 결과를 적었다.
2. `server_changes.md`
   - 서버 버전별 변경, 응답 필드, 빌더 쪽에서 할 일을 적는다.
3. `quality_fixes_design.md`
   - 실제 검색 시나리오에서 찾은 문제를 검수하고 설계했다.
   - 맨 앞 '검수 결과' 표에 문제인지, 어떤 방향을 채택했는지가 있다.
4. `reference_spec.md`
   - 처음 받은 설계서 원본 복사본이다. 지금 구현과 다른 곳이 많으니 참고용으로만 본다.

## archive/

예전 2단계 흐름(조건 추출 LLM → 에이전트)의 지시문이다. 지금은 쓰지 않는다.
