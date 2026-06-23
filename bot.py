import asyncio
import sys
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())#!/usr/bin/env python3
"""
Voice Bot - AI Patient Simulator
Calls a test line, simulates patient scenarios, records/transcribes conversations,
and identifies bugs/quality issues in the AI agent's responses.
"""

import os
import sys
import time
import argparse
import logging
from dotenv import load_dotenv

from call_manager import CallManager
from scenario_runner import ScenarioRunner
from reporter import BugReporter
from scenarios.loader import load_scenarios

load_dotenv()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("voice_bot.log"),
    ],
)
log = logging.getLogger(__name__)

TARGET_NUMBER = "+18054398008"


def parse_args():
    p = argparse.ArgumentParser(description="AI Patient Voice Bot")
    p.add_argument("--scenarios", nargs="+", help="Specific scenario IDs to run (default: all)")
    p.add_argument("--count", type=int, default=None, help="Max number of calls to make")
    p.add_argument("--delay", type=int, default=30, help="Seconds between calls (default: 30)")
    p.add_argument("--dry-run", action="store_true", help="Print scenarios without calling")
    p.add_argument("--report", action="store_true", help="Generate bug report from existing transcripts")
    return p.parse_args()


def main():
    args = parse_args()

    # Validate environment
    required_vars = ["TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_PHONE_NUMBER",
                     "OPENAI_API_KEY", "DEEPGRAM_API_KEY"]
    missing = [v for v in required_vars if not os.getenv(v)]
    if missing:
        log.error(f"Missing required env vars: {', '.join(missing)}")
        log.error("Copy .env.example to .env and fill in your credentials.")
        sys.exit(1)

    # Load scenarios
    all_scenarios = load_scenarios()
    if args.scenarios:
        scenarios = [s for s in all_scenarios if s["id"] in args.scenarios]
        if not scenarios:
            log.error(f"No scenarios matched: {args.scenarios}")
            sys.exit(1)
    else:
        scenarios = all_scenarios

    if args.count:
        scenarios = scenarios[: args.count]

    log.info(f"Loaded {len(scenarios)} scenario(s)")

    if args.dry_run:
        for s in scenarios:
            print(f"\n[{s['id']}] {s['name']}")
            print(f"  Category: {s['category']}")
            print(f"  Persona:  {s['persona']['name']}, {s['persona']['age']}")
            print(f"  Goal:     {s['goal']}")
        return

    if args.report:
        reporter = BugReporter()
        reporter.analyze_all_transcripts()
        reporter.write_report()
        return

    # Initialize components
    call_manager = CallManager(target_number=TARGET_NUMBER)
    scenario_runner = ScenarioRunner(call_manager=call_manager)
    reporter = BugReporter()

    results = []
    for i, scenario in enumerate(scenarios):
        log.info("\n" + "="*60)
        log.info(f"[{i+1}/{len(scenarios)}] Running: {scenario['name']} ({scenario['id']})")
        log.info("="*60)

        try:
            result = scenario_runner.run(scenario)
            results.append(result)
            reporter.add_result(result)
            log.info(f"鉁?Completed {scenario['id']} 鈥?transcript: {result.get('transcript_path')}")
        except Exception as e:
            log.error(f"鉁?Failed {scenario['id']}: {e}", exc_info=True)
            results.append({"scenario_id": scenario["id"], "error": str(e)})

        if i < len(scenarios) - 1:
            log.info(f"Waiting {args.delay}s before next call...")
            time.sleep(args.delay)

    # Final report
    log.info("\n" + "="*60)
    log.info("ALL CALLS COMPLETE 鈥?Generating bug report...")
    reporter.write_report()

    success = sum(1 for r in results if "error" not in r)
    log.info(f"Results: {success}/{len(results)} calls succeeded")
    log.info("Transcripts: ./transcripts/")
    log.info("Recordings:  ./recordings/")
    log.info("Bug report:  ./reports/bug_report.md")


if __name__ == "__main__":
    main()

