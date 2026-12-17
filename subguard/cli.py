"""Command line: replay demo scenarios offline, reset demo data, or run the model-backed agent."""
import argparse
import json
import os

from .config import load_env
from datetime import date

from .replay.engine import (ROOT, SCENARIOS, deliver_digests, event_day, format_goals, goal_report, load_subs,
                            monthly_total, reset, run_one, seed, won)


def check_api_key(parser: argparse.ArgumentParser) -> None:
    model_name = os.environ.get("SUBGUARD_MODEL", "openai:gpt-4.1-mini")
    key_name = "ANTHROPIC_API_KEY" if model_name.startswith("anthropic:") else "OPENAI_API_KEY" if model_name.startswith("openai:") else None
    if not key_name:
        return
    if not os.environ.get(key_name):
        parser.error(f"{key_name}가 비어 있습니다. 프로젝트 .env 파일(CI에서는 저장소 Secrets)에 키를 입력하세요.")
    if not os.environ[key_name].isascii():
        parser.error(f"{key_name}에 영문·숫자가 아닌 문자가 있습니다(예: 하이픈이 — 로 바뀜). 키를 다시 복사해 넣으세요.")


def main() -> None:
    load_env()
    parser = argparse.ArgumentParser(description="SubGuard local scenario replay")
    parser.add_argument("command", choices=["run", "reset", "agent", "eval"])
    parser.add_argument("scenario", nargs="?", default="all", choices=["all", *SCENARIOS])
    parser.add_argument("--runs", type=int, default=1, help="eval only: repeat the evaluation and summarize (default 1)")
    args = parser.parse_args()
    if args.command == "reset":
        reset()
        print("Demo data reset")
        return
    if args.command == "eval":
        from .evaluate import evaluate, evaluate_repeated, is_auth_error, print_report, print_summary
        if args.runs < 1:
            parser.error("--runs must be at least 1")
        check_api_key(parser)
        names = None if args.scenario == "all" else [args.scenario]
        try:
            if args.runs == 1:
                print_report(evaluate(names))
            else:
                def progress(done, report):
                    print(f"  {done}/{args.runs}회 완료: 판단 일치율 {report['decision_accuracy']:.0%}", flush=True)
                print_summary(evaluate_repeated(args.runs, names, progress=progress))
        except Exception as error:
            if not is_auth_error(error):
                raise
            parser.exit(1, "API 키 인증에 실패했습니다(401). .env의 키가 대시보드의 키와 같은지 확인하세요.\n")
        return
    if args.command == "agent":
        if args.scenario == "all":
            parser.error("agent needs one scenario name")
        from .agent import run_event
        check_api_key(parser)
        seed()
        event = json.loads((ROOT / "inbox" / "charges" / f"{args.scenario}.json").read_text())
        # Tools judge dates against DEMO_TODAY; without it they would use the real date.
        os.environ["SUBGUARD_DATA"] = str(ROOT.resolve())
        os.environ["DEMO_TODAY"] = event_day(event).isoformat()
        if event.get("variant"):
            os.environ["SUBGUARD_VARIANT"] = event["variant"]

        def ask(card: dict) -> dict:
            print(json.dumps(card, ensure_ascii=False, indent=2))
            decision = input("approve / edit / reject: ").strip()
            if decision not in ("approve", "edit", "reject"):
                parser.error("Invalid approval decision")
            entry = {"type": decision}
            if decision == "reject":
                entry["message"] = input("Reason: ")
            if decision == "edit":
                entry["edited_action"] = json.loads(input("Edited action JSON: "))
            return entry

        run = run_event(event, ask, thread_id=f"live-{args.scenario}")
        print(run["final"])
        if run["reminders"]:
            print(f"(완료 확인 리마인드 {len(run['reminders'])}회)")
        for digest in deliver_digests():
            print("\n" + digest)
        return
    if args.scenario == "all":
        reset()
    for name in SCENARIOS if args.scenario == "all" else [args.scenario]:
        result = run_one(name)
        outcome = f", {result['outcome']}" if result.get("outcome") else ""
        print(f"{name}: {result['decision']} ({result['reason']}{outcome})")
    for digest in deliver_digests():
        print("\n" + digest)
    print(f"\n월 구독 합계(체험·확인 대기 포함): {won(monthly_total(load_subs(ROOT)))}")
    print("목표 현황 (AGENTS.md §2)")
    for line in format_goals(goal_report(ROOT, date.fromisoformat(os.environ["DEMO_TODAY"]))):
        print("  " + line)
    print(f"Traces: {ROOT / 'traces'}")


if __name__ == "__main__":
    main()
