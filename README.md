# SubGuard Python MVP

구독 결제를 식별하고, 필수 백업 서비스를 보호하고, 해지·환불 문의를 승인 뒤 로컬 `outbox/`에 기록하는 데모입니다. Python 3.11 이상과 `deepagents.create_deep_agent`를 사용합니다.

## 구조

```text
subguard/
  agent.py       Deep Agents 조립: 시스템 프롬프트, 메모리, 서브에이전트 3종, interrupt_on
  prompts.py     첨부 system_prompt.md의 SYSTEM_PROMPT 및 서브에이전트 프롬프트
  tools.py       7개 도메인 도구
  approval.py    오프라인 모델로 실제 interrupt/Command(resume) 검증
  cli.py         시나리오 판단·실행·감사 로그
  fixtures.py    데모 데이터 생성
data/
  AGENTS.md      실행 중 갱신되는 사용자 메모리
  AGENTS.base.md 재실행용 원본 메모리
  subscriptions.json, inbox/charges/, receipts/, policies/, usage_logs/
  variants/2c/  과거 백업 중단 상태
  drafts/, outbox/, decisions/, traces/  실행 후 생성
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

Anthropic을 쓰면 `.[anthropic]`, `ANTHROPIC_API_KEY`, `SUBGUARD_MODEL=anthropic:claude-sonnet-4-6`을 설정합니다. `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY=...`는 선택 사항입니다.

## 실행

```bash
export DEMO_TODAY=2026-12-13
.venv/bin/python -m subguard.cli run all
```

`run all`은 데모 장부와 메모리를 초기화한 뒤 시나리오 1 → 2 → 사용자 확인 → 2-B → 2-C → 3 → 4 → 다음 회차 → 5 순서로 실행합니다. 개별 실행은 `run s3-trial`처럼 호출합니다. `reset`은 데모 실행 산출물과 장부를 초기 상태로 되돌립니다. `SUBGUARD_DATA`로 데이터 폴더를 바꿀 수 있습니다. 7개 구독의 예상 월 합계는 밀리 확인 후 81,490원, 무료체험 해지 승인 후 54,490원입니다.

오프라인 재생은 입력과 `AGENTS.md` 수치에 따라 판단하며, **실제 Deep Agents 그래프**에서 `submit_cancellation` 및 `send_email` 호출을 중단시킵니다. 승인 전 `outbox/` 스냅샷이 같음을 검증하고 `Command(resume={"decisions": [...]})`로 승인 또는 거절을 적용합니다. `traces/*.json`에는 입력, 근거, 도구 호출, 승인 카드, 재개 결정, 최종 행동이 담깁니다. `decisions/*.md`는 모든 판단의 간단한 감사 기록입니다. `outbox/*.json`은 실제 발송이나 서비스 해지가 아닌 로컬 실행 결과입니다.

API 키가 있으면 모델이 판단하는 경로도 실행할 수 있습니다.

```bash
.venv/bin/python -m subguard.cli agent s3-trial
```

이 경로는 터미널에서 승인·수정·거절을 받아 같은 스레드에서 재개합니다. 모델의 자율 판단은 비결정적이므로 재현 가능한 시나리오 검증에는 `run all`을 사용합니다.

## 데모 데이터에 대한 메모

첨부 문서에는 충돌이 있습니다. 쿠팡와우 가격은 4,990원인데 원본 `AGENTS.md`의 `unused_min_monthly_krw`는 5,000원이라 미사용 해지 제안이 성립하지 않습니다. 시나리오 4를 실행할 수 있도록 **데모 메모리의 해당 값만 4,990원**으로 조정했습니다. 판단 코드는 수치를 하드코딩하지 않고 `data/AGENTS.md` 표에서 읽습니다.

첨부 `AGENTS.md`에는 쿠팡와우 거절과 밀리의 서재 확인이 이미 기록돼 있어 시나리오의 초기 상태와 맞지 않습니다. `AGENTS.base.md`에서는 그 두 행을 제외했고, 거절 시 §4·§5가 실제로 갱신됩니다. 밀리의 서재는 ASK 상태로 남기며 별도 사용자 확인 전에는 확정하지 않습니다. 모든 정책과 연락처는 `example.invalid` 데모 스냅샷이므로 실제 서비스 약관이나 발송처로 사용하지 않습니다.

원본에는 7개 구독의 전체 금액 내역이 없어 멜론의 데모 금액을 7,900원으로 두었습니다. 이 값으로 밀리 식별 후 월 81,490원, 승인된 해지 후 54,490원을 재현합니다.

참고 API: [create_deep_agent](https://reference.langchain.com/python/deepagents/graph/create_deep_agent), [Human in the loop](https://docs.langchain.com/oss/python/langchain/human-in-the-loop).

## Fasoo DRM 환경 오류

`UnicodeDecodeError`가 `pydantic`의 `entry_points.txt` 읽기 중 발생하면, 로컬 Fasoo DRM이 `.venv`의 선택적 패키지 메타데이터를 암호화했을 수 있습니다. `scripts/repair_fasoo_venv.py`는 `\x9b DRMONE`으로 시작하는 `entry_points.txt`만 `.fasoo-backup`으로 옮깁니다.

```bash
.venv/bin/python scripts/repair_fasoo_venv.py
.venv/bin/python -m subguard.cli run all
```
