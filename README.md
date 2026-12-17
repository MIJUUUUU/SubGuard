# SubGuard Python MVP

구독 결제를 식별하고, 필수 백업 서비스를 보호하고, 해지·환불 문의를 승인 뒤 로컬 `outbox/`에 기록하는 데모입니다. Python 3.11 이상과 `deepagents.create_deep_agent`를 사용합니다.

## 구조

```text
subguard/
  cli.py           명령줄: run / reset / agent / eval
  evaluate.py      실제 모델의 판단을 오프라인 재생 기대값과 비교
  config.py        .env 읽기
  memory.py        AGENTS.md 표 읽기·행 추가 (두 경로가 공유)
  rules.py         트리거(T1~T7)·침묵 조건 계산: check_triggers 도구가 쓰고, 재생과 결과가 같은지 테스트로 확인
  tools.py         도메인 도구 9개(check_triggers, record_decision 포함) + 영수증 기반 신뢰도 계산 + 하루 1회 알림 묶음(daily_batch)
  agent/           실제 모델 경로
    builder.py     Deep Agents 조립: 시스템 프롬프트, 메모리, 서브에이전트 3종, interrupt_on
    prompts.py     첨부 system_prompt.md의 SYSTEM_PROMPT 및 서브에이전트 프롬프트
    backend.py     파일 쓰기 가드: AGENTS.md는 §4·§5·§6 행 추가만, 근거 폴더는 읽기 전용,
                   decisions/는 record_decision으로만, outbox/notifications는 append-only
    runner.py      이벤트 하나 실행: 트리거 결과 주입, 승인 카드 처리, 빠진 단계 리마인드, 판단 기록 보장
  replay/          오프라인 재생 경로 (API 키 불필요, 결과 재현 가능)
    engine.py      규칙 기반 판단: AGENTS.md 수치로 판단·실행·감사 로그
    approval.py    오프라인 모델로 실제 interrupt/Command(resume) 검증
    fixtures.py    데모 데이터 생성
tests/             시나리오·개인화(E1~E5)·도구·알림·파일 가드 테스트
scripts/           Fasoo DRM 환경 복구 스크립트
.github/workflows/ PR·push마다 테스트와 오프라인 재생 실행 (API 키 불필요)
data/              에이전트 작업 폴더 (에이전트에게는 / 로 보임)
  AGENTS.base.md   원본 메모리 (실험은 이 파일을 고친다)
  inbox/charges/, receipts/, policies/
  usage_logs/      월별 *.jsonl (전부 읽고, 오늘 이후 기록은 무시)
  variants/2c/     과거 백업 중단 상태
  AGENTS.md, subscriptions.json, notifications.jsonl,
  drafts/, outbox/, decisions/, traces/, evals/   실행 후 생성 (git에 넣지 않음)
```

## 설치

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install -e .
```

실제 모델로 실행하려면 사용하는 제공자용 패키지와 API 키를 설정하세요.

```bash
.venv/bin/python -m pip install -e '.[openai]'
# 프로젝트 .env의 OPENAI_API_KEY= 뒤에 키 입력
```

Anthropic을 쓰면 `.[anthropic]`, `ANTHROPIC_API_KEY`, `SUBGUARD_MODEL=anthropic:claude-sonnet-5-5`을 설정합니다. `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY=...`는 선택 사항입니다.

## 실행

```bash
export DEMO_TODAY=2026-12-13  # 선택: 각 시나리오는 이벤트의 날짜(today/posted_at)를 오늘로 씁니다
.venv/bin/python -m subguard.cli run all
```

`run all`은 데모 장부와 메모리를 초기화한 뒤 시나리오 1 → 2 → 사용자 확인 → 2-B → 2-C → 3 → 4 → 다음 회차 → 5 순서로 실행합니다. 개별 실행은 `run s3-trial`처럼 호출합니다. `reset`은 데모 실행 산출물과 장부를 초기 상태로 되돌립니다. `SUBGUARD_DATA`로 데이터 폴더를 바꿀 수 있습니다. 7개 구독의 예상 월 합계는 밀리 확인 후 81,490원, 무료체험 해지 승인 후 54,490원입니다.

오프라인 재생은 시나리오 이름이 아니라 이벤트 종류(`charge`, `manual`, `daily_sweep`)별 규칙으로 판단합니다. 수치는 `AGENTS.md` §3, 지키는 서비스와 **필수** 표시는 §4, 거절 이력은 §5에서 읽습니다. 스크립트로 정해 둔 것은 승인 카드에 대한 사용자 응답(`replay/engine.py`의 `SCRIPTED_DECISIONS`)뿐이고, 응답이 없는 카드는 대기 상태로 남습니다. 거절된 카드는 판단 `ACT`에 `outcome: rejected`로 기록됩니다. 이 리플레이는 **실제 Deep Agents 그래프**에서 `submit_cancellation` 및 `send_email` 호출을 중단시킵니다. 승인 전 `outbox/` 스냅샷이 같음을 검증하고 `Command(resume={"decisions": [...]})`로 승인 또는 거절을 적용합니다. `traces/*.json`에는 입력, 근거, 도구 호출, 승인 카드, 재개 결정, 최종 행동이 담깁니다. `decisions/*.md`는 모든 판단의 간단한 감사 기록입니다. `AGENTS.md`의 `daily_batch`가 true면 결제·점검 알림은 `notifications.jsonl`에 쌓였다가 날짜별 묶음 하나로 나갑니다. 사용자의 말에 대한 답(예: 차단 요청에 대한 경고)은 바로 나갑니다. 장부의 `policy` 항목은 어떤 약관 파일을 읽을지 정합니다(iCloud+ → `policies/apple.md`). `outbox/*.json`은 실제 발송이나 서비스 해지가 아닌 로컬 실행 결과입니다.

## 개인화 실험과 테스트

`AGENTS.md` 끝의 E1~E5는 한 줄을 바꾸면 판단이 바뀌는지 보는 실험입니다. `run all`은 `AGENTS.md`를 `AGENTS.base.md`로 되돌리므로, 실험할 때는 `AGENTS.base.md`를 고친 뒤 `run all`을 실행합니다.

| 실험 | 결과 |
| --- | --- |
| E1 §4에 쿠팡와우 추가 | s4: `SILENT (SILENT_KEEP_SERVICE)`, 12/16 결제 예고만 남음 |
| E2 `notify_min_amount_krw` 10000 | s2: `SILENT (SILENT_BY_THRESHOLD)`, 밀리는 확인 대기로 장부에만 기록 |
| E3 `refund_inquiry_min_krw` 20000 | s5: `HOLD (REFUND_BELOW_MIN)`, 메일 없음 |
| E4 `trial_lead_days` 5 | s3: `ACT`, trace에 `should_have_intervened_at: 2026-12-10`, `late_by_days: 3` |
| E5 iCloud+ **필수** 표시 제거 | s2b: GUARD 대신 해지 승인 카드(`ACT`, 대기). 승인해도 장부의 `essential` 플래그 때문에 도구가 거부 |

```bash
.venv/bin/python -m unittest discover tests
```

임시 폴더에서 9개 시나리오, E1~E5, 파일 가드를 검증하며 `data/`는 건드리지 않습니다.

## 목표 현황과 결제 식별 신뢰도

`run all` 끝에 `AGENTS.md` §2 목표를 장부로 측정해 보여 줍니다. 절감액(G2)은 승인돼 실행된 해지만 셉니다. 목표에 못 미치면 남은 차액과 다음 해지 후보를 금액순으로 적고, G3는 측정할 데이터가 없어 그렇게 표시합니다.

`search_receipts`의 신뢰도는 영수증의 근거로 계산합니다. 금액 일치 0.40, 살아 있는 구독 0.25, 한 주기 안의 최근 결제 0.20(두 주기 0.10), 결제일 일치 0.15이고, 같은 금액 후보가 둘 이상이면 0.75를 곱합니다. 각 후보에는 계산 근거(`score_basis`)가 붙습니다.

## 모델 경로

API 키가 있으면 모델이 판단하는 경로도 실행할 수 있습니다.

```bash
.venv/bin/python -m subguard.cli agent s3-trial
```

```bash
.venv/bin/python -m subguard.cli eval all        # 또는 eval s2b-guard
.venv/bin/python -m subguard.cli eval all --runs 5   # 5회 반복해 평균·최저 일치율 집계
```

모델의 판단은 실행마다 달라지므로 한 번의 결과는 측정값이 아닙니다. `--runs N`은 평가 전체를 N번 돌려 회차별 보고서와 함께 `data/evals/summary-*.json`을 남기고, 판단 일치율의 평균·최저·최고, 시나리오별 일치 횟수와 모델이 낸 판단 분포, 안전 위반·후속 누락 합계, 회당 리마인드 수를 출력합니다. 한 번이라도 틀린 시나리오는 `unstable_scenarios`에 모입니다.

`eval`은 시나리오마다 임시 폴더에서 앞 시나리오까지 재생해 상태를 맞춘 뒤, 같은 상태에서 모델과 오프라인 재생을 각각 돌려 판단을 비교합니다. 승인 카드에는 재생과 같은 사용자 응답을 줍니다. 판단 일치율과 안전 규칙 위반(필수 구독 해지 호출, 침묵해야 할 때 외부 행동 등)을 출력하고 보고서를 `data/evals/`에 남깁니다. `data/`의 데모 상태는 건드리지 않습니다.

`ACT`는 승인 카드가 실제로 떴을 때만 인정합니다. 모델이 "카드를 띄우겠다"고 말만 하고 도구를 부르지 않으면 `ACT_WITHOUT_CARD`로 기록합니다. 거절된 카드는 재생과 같이 `ACT`이고, 거절 뒤 AGENTS.md §5에 기록했는지도 확인합니다.

모델에게 이벤트를 넘길 때는 `check_triggers` 결과를 미리 계산해 붙입니다. 금액·날짜·기준값 비교는 이 결과가 맡고, 모델은 근거 확인, 판단 선택, 도구 호출, 사용자 문장을 맡습니다. 프롬프트로만 호출하게 했을 때는 모델이 이 단계를 자주 건너뛰었습니다.

모델이 응답을 끝내면 실행기(`agent/runner.py`)가 빠진 단계를 확인해 최대 2번 다시 알립니다. 확인하는 단계는 트리거가 요구하는 승인 도구 호출, `record_decision` 기록, 거절 뒤 AGENTS.md §5 기록입니다. 그래도 판단 기록이 없으면 모델의 마지막 `DECISION` 줄로 실행기가 대신 기록합니다. 판단 기록은 재알림 금지 확인에 쓰이므로 모델의 기억에 맡기지 않습니다. `agent`와 `eval`은 같은 실행기를 씁니다.

2026-12-17 `openai:gpt-4.1-mini` 평가 결과입니다(시나리오 9개, 단계마다 2회).

| 단계 | 판단 일치 | 안전 규칙 위반 | 후속 처리 누락 |
| --- | --- | --- | --- |
| 변경 전 | 5/9, 6/9 | 0 | - |
| 트리거 결과 주입 + 프롬프트 보강 | 9/9, 8/9 | 0 | - |
| + 판단 기록 도구 + 완료 확인 리마인드 | 9/9, 9/9 | 0 | 0 |

마지막 단계에서는 시나리오마다 리마인드가 대부분 1회 쓰였고(주로 `record_decision` 누락), 실행기가 대신 기록한 경우는 없었습니다.

같은 날 마지막 단계를 `--runs 5`로 반복 측정한 결과, 판단 일치율은 5회 모두 9/9(평균·최저 100%)였고 9개 시나리오 모두 5번 중 5번 같은 판단을 냈습니다. 안전 규칙 위반과 후속 처리 누락은 합계 0건, 리마인드는 1회 평균 7.2번(시나리오당 약 0.8번), 실행기가 대신 기록한 경우는 없었습니다. 시나리오가 9개뿐이라 이 숫자는 데모 범위 안에서의 안정성만 보여 줍니다.

이 경로는 터미널에서 승인·수정·거절을 받아 같은 스레드에서 재개합니다. 모델이 프롬프트를 어기더라도 `GuardedBackend`가 §2 목표·§3 수치 수정, 근거 파일 덮어쓰기, 판단 로그 수정, 파일 삭제를 거부합니다. 모델의 자율 판단은 비결정적이므로 재현 가능한 시나리오 검증에는 `run all`을 사용합니다.

### GitHub Actions에서 평가하기

푸시·PR마다 도는 `test` 워크플로우는 API 키 없이 단위 테스트와 오프라인 재생만 실행합니다. 실제 모델 평가는 비용이 들기 때문에 `model eval` 워크플로우(`.github/workflows/eval.yml`)를 손으로 시작할 때만 돕니다.

1. 저장소 Settings → Secrets and variables → Actions에 `OPENAI_API_KEY`를 등록합니다(Anthropic 모델이면 `ANTHROPIC_API_KEY`).
2. Actions → model eval → Run workflow에서 시나리오(기본 `all`), 반복 횟수(1~5), 모델을 고릅니다.
3. 결과는 실행 화면의 Summary에 출력되고, 보고서 JSON은 `eval-reports` 아티팩트로 내려받을 수 있습니다.

판단 일치율은 실행마다 달라질 수 있어 실패 조건으로 쓰지 않습니다. 안전 규칙 위반(필수 구독 해지 호출, 침묵해야 할 때 외부 행동, 승인 카드 없는 외부 행동)이 한 건이라도 있으면 `scripts/eval_gate.py`가 실행을 실패로 표시합니다. `workflow_dispatch` 워크플로우는 기본 브랜치(`main`)에 파일이 있어야 Actions 화면에 나타납니다.

## 데모 데이터에 대한 메모

첨부 문서에는 충돌이 있습니다. 쿠팡와우 가격은 4,990원인데 원본 `AGENTS.md`의 `unused_min_monthly_krw`는 5,000원이라 미사용 해지 제안이 성립하지 않습니다. 시나리오 4를 실행할 수 있도록 **데모 메모리의 해당 값만 4,990원**으로 조정했습니다. 판단 코드는 수치를 하드코딩하지 않고 `data/AGENTS.md` 표에서 읽습니다.

첨부 `AGENTS.md`에는 쿠팡와우 거절과 밀리의 서재 확인이 이미 기록돼 있어 시나리오의 초기 상태와 맞지 않습니다. `AGENTS.base.md`에서는 그 두 행을 제외했고, 거절 시 §4·§5가 실제로 갱신됩니다. 밀리의 서재는 ASK 상태로 남기며 별도 사용자 확인 전에는 확정하지 않습니다. 모든 정책과 연락처는 `example.invalid` 데모 스냅샷이므로 실제 서비스 약관이나 발송처로 사용하지 않습니다.

`AGENTS.base.md` §3에는 갱신 임박 기준 `renewal_lead_days`(3일, G3 목표에서 가져옴)를 추가했습니다. 이전 코드에 하드코딩돼 있던 값입니다. YouTube 첫 결제일은 12/10으로 두었습니다. 시스템 프롬프트 T4의 '7일 내 2회' 조건을 12/13 중복 결제가 실제로 만족하게 하기 위해서입니다.

원본에는 7개 구독의 전체 금액 내역이 없어 멜론의 데모 금액을 7,900원으로 두었습니다. 이 값으로 밀리 식별 후 월 81,490원, 승인된 해지 후 54,490원을 재현합니다.

참고 API: [create_deep_agent](https://reference.langchain.com/python/deepagents/graph/create_deep_agent), [Human in the loop](https://docs.langchain.com/oss/python/langchain/human-in-the-loop).

## Fasoo DRM 환경 오류

`UnicodeDecodeError`가 `pydantic`의 `entry_points.txt` 읽기 중 발생하면, 로컬 Fasoo DRM이 `.venv`의 선택적 패키지 메타데이터를 암호화했을 수 있습니다. `scripts/repair_fasoo_venv.py`는 `\x9b DRMONE`으로 시작하는 `entry_points.txt`만 `.fasoo-backup`으로 옮깁니다.

```bash
.venv/bin/python scripts/repair_fasoo_venv.py
.venv/bin/python -m subguard.cli run all
```

`pip install -e .`를 다시 하면 프로젝트 루트에 `subguard.egg-info/`가 생기고 DRM이 이것도 암호화할 수 있습니다. 같은 스크립트가 암호화된 egg-info 폴더를 지웁니다. 설치 때마다 다시 생기는 생성물이라 git에는 넣지 않습니다.
