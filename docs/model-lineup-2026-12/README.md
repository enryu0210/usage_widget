# 2026-12 모델 라인업 변경 대응

- 작성일: 2026-12-15
- 상태: 구현 완료 (미커밋 시점 기준 문서)

## 1. 확인한 변경 사항 (2026-12-15 기준)

뉴스는 참고만 하고, **위젯이 실제로 받는 API 응답**을 실계정으로 덤프해 판단했다.

| 서비스 | 바깥 소식 | 실제 API 응답 | 위젯 영향 |
|---|---|---|---|
| Gemini | 11/30~12/1 개인 요금제에서 **Gemini 4 Argon·3.8 Flash 제거**(Enterprise 전용). 남은 모델 Neon·Carbon·Hydrogen·Orchestrator + Claude Opus/Sonnet 5.5 | `retrieveUserQuotaSummary` 그룹이 `Gemini Models`(Neon·Carbon·Hydrogen 공유) + `Claude and GPT models`(Opus/Sonnet 5.5) 둘뿐. Argon 그룹 없음 | Argon 카드가 늘 빨간 "대상 요금제 아님"으로 남음 → **카드 제거** |
| Claude | 11/9 Fable 5.2·Mythos 5.2 출시. Max/Ultra 는 주간 한도의 최대 50% 를 Fable 에 쓸 수 있고 사용량 화면에 Fable 막대가 따로 뜸. Pro 는 Fable 이 사용 크레딧 과금 | usage 응답에 **`limits` 배열**이 새로 생김(`kind`: `session` / `weekly_all` / `weekly_scoped`). PRO 계정은 `session`·`weekly_all` 만. `seven_day_opus`/`sonnet` 은 null | 모델별 한도가 `limits` 에만 나오므로 **`limits` 우선 파싱**으로 전환 |
| Codex | 12/11 GPT-6.3 Astra 출시·Codex 기본 모델, 12/23 GPT-5.6 Sol/Terra 퇴역 예정 | `model_usage` 키는 여전히 `gpt-6-astra`. 한도 창은 주간(604800초) 하나뿐(`secondary_window` null) | **변경 불필요.** 키가 `gpt-6.3-astra` 로 바뀌어도 `_model_label` 이 `GPT-6.3 Astra` 로 표시 |

Claude `limits` 스키마 근거: 로컬 Claude Code 바이너리의 스키마 설명
"The server's meter kind, e.g. 'session', 'weekly_all' or 'weekly_scoped'. Classify a row on this, never on a label."
"What a scoped row is for, a model or a surface, with the server's display label."

## 2. 바뀐 동작

- **Gemini**: 카드 4개 → 3개 (Claude, Codex, Gemini). `fetch_gemini_and_argon()` → `fetch_gemini()`.
  메인 행은 그룹 이름이 아니라 `bucketId` 가 `gemini-` 로 시작하는지로 가린다 —
  Enterprise 에 남은 `Gemini 4 Argon` 같은 그룹이 와도 메인 행과 라벨이 겹치지 않고 세부 행
  (`Gemini 4 Argon · 7일 주간 잔여`)으로 들어간다.
- **Claude**: `limits` 가 있으면
  - `session` → `5시간 세션 잔여` (키 `claude.five_hour`), `weekly_all` → `7일 주간 잔여` (키 `claude.seven_day`)
    — 예전과 같은 키라 ⚙ 설정이 그대로 유지된다.
  - 그 밖의 행(`weekly_scoped` 등) → `7일 <scope 이름> 잔여` 세부 행 (키 `claude.<kind>.<이름>`).
    예: Max 요금제의 Fable 한도 → `7일 Fable 잔여`.
  - `limits` 가 없으면 예전 키(`five_hour`, `seven_day`, `seven_day_sonnet`, `seven_day_opus`)로 처리.
  - 예전 `seven_day_*` 접두어 추측은 없앴다. 실응답에 `seven_day_cowork`, `seven_day_oauth_apps`,
    `seven_day_omelette` 처럼 **모델이 아닌** 키가 섞여 있어 값이 오면 엉뚱한 행이 생길 수 있었다.

## 3. 한계 / 남은 확인

- `weekly_scoped` 행의 `scope` 실제 모양은 **미확인** (PRO 계정은 늘 null).
  `display_label`/`label`/`display_name`/`name`/... 를 차례로 시도한다 (`providers/claude.py` `_scope_name`).
  Max 계정 응답을 보면 필드 하나로 줄인다. 이름을 못 찾으면 `7일 weekly_scoped 잔여` 로 보인다.
- 사용자 `display.json` 의 `hidden_cards` 에 `"Argon"` 이 남아 있어도 무해하다(해당 카드가 없을 뿐).
- 앱 아이콘(`assets/icon.ico`)의 보라색(Argon) 막대는 그대로 둠 — 로고일 뿐 기능과 무관.

## 4. 검증 (2026-12-15)

- `python test_providers.py` → 12개 OK (Gemini 그룹 분류, Claude `limits` 파싱 테스트 갱신)
- `python -m providers` → 실계정 Claude PRO / Codex PROLITE / Gemini GOOGLE AI PRO 3개 카드 조회 성공
- `python widget.py --check` → `WIDGET_CHECK_OK: 3 provider cards rendered successfully. tray=on`
