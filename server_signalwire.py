"""
server_signalwire.py — Unified single-process voice bot (SignalWire telephony).

Architecture:
  - FastAPI server handles TwiML webhooks
  - SignalWire <Say> speaks patient lines (no TTS needed)
  - SignalWire <Gather> captures agent speech via its own STT
  - GPT-4o generates next patient reply on each gather callback
  - Full conversation captured via SignalWire recording
"""

import os
import sys
import json
import time
import asyncio
import logging
import argparse
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import uvicorn
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Request, Form
from fastapi.responses import Response
from openai import OpenAI
from signalwire.rest import Client as SignalWireClient

from scenarios.loader import load_scenarios
from reporter import BugReporter

load_dotenv()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler("voice_bot.log", encoding="utf-8")],
)
log = logging.getLogger("voicebot")
logging.getLogger("uvicorn").setLevel(logging.WARNING)
logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)

TARGET_NUMBER = "+18054398008"
SERVER_PORT = 8080
GPT_MODEL = "gpt-4o"
MAX_TURNS = 8

# ─── In-memory call state ───────────────────────────────────────────────────
# Maps call_sid → CallState
_calls: dict = {}
_call_done_events: dict = {}  # scenario_id → asyncio.Event


class CallState:
    def __init__(self, scenario: dict, call_sid: str):
        self.scenario = scenario
        self.call_sid = call_sid
        self.turns: list = []
        self.history: list = []
        self.turn_count: int = 0
        self.done: bool = False


# ════════════════════════════ FastAPI app ════════════════════════════════════
app = FastAPI()
openai_client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY", ""))

def build_twiml_say_gather(say_text: str, gather_action: str, voice: str = "Polly.Joanna") -> str:
    """Build TwiML that speaks text then listens for agent response."""
    say_text = say_text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Say voice="{voice}">{say_text}</Say>
    <Pause length="1"/>
    <Gather input="speech" timeout="15" speechTimeout="2" action="{gather_action}" method="POST">
    </Gather>
    <Say voice="{voice}">Are you still there?</Say>
</Response>"""

def build_twiml_say_hangup(say_text: str, voice: str = "Polly.Joanna") -> str:
    """Build TwiML that speaks farewell and hangs up."""
    say_text = say_text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Say voice="{voice}">{say_text}</Say>
    <Hangup/>
</Response>"""


def build_twiml_hangup() -> str:
    return """<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Hangup/>
</Response>"""


def get_patient_reply(state: CallState, agent_said: Optional[str]) -> str:
    """Ask GPT-4o for the next patient reply."""
    scenario = state.scenario
    p = scenario["persona"]
    edges = "\n".join(f"- {e}" for e in scenario.get("edge_cases", []))
    system = f"""You are roleplaying as a patient calling a medical AI phone assistant.

PERSONA: {p['name']}, age {p['age']}. {p.get('background', '')}
Speaking style: {p.get('style', 'conversational')}. Emotion: {p.get('emotion', 'calm')}.

GOAL: {scenario['goal']}

EDGE CASES TO PROBE:
{edges}

RULES:
1. Keep responses SHORT - 1-2 sentences max, like a real phone call.
2. Push back if the agent is wrong or vague.
3. Never break character or mention being an AI.
4. Append [END_CALL] when your goal is fully met or conversation naturally ends.
5. Invent plausible details if asked (DOB, address, etc.)."""

    if agent_said:
        state.history.append({"role": "user", "content": f"Agent said: {agent_said}"})
    else:
        state.history.append({"role": "user", "content": "Call just connected. Introduce yourself and state your reason for calling."})

    response = openai_client.chat.completions.create(
        model=GPT_MODEL,
        messages=[{"role": "system", "content": system}] + state.history,
        max_tokens=150,
        temperature=0.7,
    )
    reply = response.choices[0].message.content.strip()
    state.history.append({"role": "assistant", "content": reply})
    return reply


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/twiml/{scenario_id}")
async def twiml_start(scenario_id: str, request: Request):
    """Initial TwiML — patient introduces themselves."""
    form = await request.form()
    call_sid = form.get("CallSid", "unknown")
    public = os.environ.get("WS_PUBLIC_URL", "")

    # Find scenario
    from scenarios.loader import load_scenarios
    scenarios = load_scenarios()
    scenario = next((s for s in scenarios if s["id"] == scenario_id), None)
    if not scenario:
        return Response(content=build_twiml_hangup(), media_type="text/xml")

    # Create call state
    state = CallState(scenario, call_sid)
    _calls[call_sid] = state

    # Mark as connected for the waiting driver
    if scenario_id in _call_done_events:
        # Store call_sid so driver can look it up
        _call_done_events[scenario_id + "_sid"] = call_sid
        _call_done_events[scenario_id].set()

    # Don't speak yet — listen for agent greeting first
    gather_url = f"{public}/gather/{call_sid}"
    return Response(content=build_twiml_say_gather_with_intro_pause("", gather_url), media_type="text/xml")

    gather_url = f"{public}/gather/{call_sid}"
    return Response(content=build_twiml_say_gather(opening, gather_url), media_type="text/xml")

def build_twiml_say_gather_with_intro_pause(say_text: str, gather_action: str, voice: str = "Polly.Joanna") -> str:
    """First turn only — wait for agent to finish greeting before patient speaks."""
    say_text = say_text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Gather input="speech" timeout="20" speechTimeout="2" action="{gather_action}" method="POST">
    </Gather>
</Response>"""

@app.post("/gather/{call_sid}")
async def gather_response(call_sid: str, request: Request):
    """Called by SignalWire after agent speaks — agent's words are in SpeechResult."""
    form = await request.form()
    agent_said = form.get("SpeechResult", "").strip()
    public = os.environ.get("WS_PUBLIC_URL", "")

    state = _calls.get(call_sid)
    if not state:
        return Response(content=build_twiml_hangup(), media_type="text/xml")

    if agent_said:
        log.info(f"AGENT ({state.scenario['id']}): {agent_said}")
        state.turns.append({"role": "agent", "text": agent_said, "timestamp": datetime.now().strftime("%H:%M:%S")})

    if state.turn_count >= MAX_TURNS:
        state.done = True
        _signal_done(state)
        return Response(content=build_twiml_say_hangup("Thank you for your help. Goodbye!"), media_type="text/xml")

    # Generate next patient reply
    reply = get_patient_reply(state, agent_said if agent_said else None)
    end_call = "[END_CALL]" in reply
    reply = reply.replace("[END_CALL]", "").strip()

    if not reply:
        reply = "Thank you, goodbye!"
        end_call = True

    state.turns.append({"role": "patient", "text": reply, "timestamp": datetime.now().strftime("%H:%M:%S")})
    state.turn_count += 1
    log.info(f"PATIENT ({state.scenario['id']}): {reply}")

    if end_call or state.turn_count >= MAX_TURNS:
        state.done = True
        _signal_done(state)
        return Response(content=build_twiml_say_hangup(reply), media_type="text/xml")

    gather_url = f"{public}/gather/{call_sid}"
    return Response(content=build_twiml_say_gather(reply, gather_url), media_type="text/xml")


def _signal_done(state: CallState):
    """Signal the driver that the conversation is done."""
    sid = state.scenario["id"]
    key = sid + "_done"
    if key in _call_done_events:
        _call_done_events[key].set()


# ════════════════════════════ Call Driver ════════════════════════════════════
class PatientDriver:
    def __init__(self):
        self.client = SignalWireClient(
            os.environ["SIGNALWIRE_PROJECT_ID"],
            os.environ["SIGNALWIRE_API_TOKEN"],
            signalwire_space_url=os.environ["SIGNALWIRE_SPACE_URL"],
        )
        self.from_number = os.environ["SIGNALWIRE_FROM_NUMBER"]
        Path("transcripts").mkdir(exist_ok=True)
        Path("recordings").mkdir(exist_ok=True)

    async def run_scenario(self, scenario: dict) -> dict:
        sid = scenario["id"]
        call_id = f"{sid}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        public = os.environ["WS_PUBLIC_URL"]

        # Set up events
        connect_event = asyncio.Event()
        done_event = asyncio.Event()
        _call_done_events[sid] = connect_event
        _call_done_events[sid + "_done"] = done_event

        twiml_url = f"{public}/twiml/{sid}"
        log.info(f"Placing call to {TARGET_NUMBER}...")
        call = self.client.calls.create(
            to=TARGET_NUMBER,
            from_=self.from_number,
            url=twiml_url,
            method="POST",
            record=True,
        )
        log.info(f"Call SID: {call.sid}")

        # Wait for call to connect (twiml_start fires the event)
        log.info("Waiting for call to connect...")
        try:
            await asyncio.wait_for(connect_event.wait(), timeout=60)
        except asyncio.TimeoutError:
            log.error("Call never connected")
            return {"scenario_id": sid, "error": "no_connect"}

        # Get actual call_sid from state
        actual_call_sid = _call_done_events.get(sid + "_sid", call.sid)
        log.info(f"Call connected, actual SID: {actual_call_sid}")

        # Wait for conversation to finish (up to 3 minutes)
        try:
            await asyncio.wait_for(done_event.wait(), timeout=180)
            log.info("Conversation finished normally")
        except asyncio.TimeoutError:
            log.warning("Conversation timed out after 3 minutes")

        # Give SignalWire a moment to finalize recording
        await asyncio.sleep(3)

        # Get state
        state = _calls.get(actual_call_sid)
        if not state:
            # Try original call.sid
            state = _calls.get(call.sid)

        turns = state.turns if state else []

        # Save transcript
        txt_path = self._save_transcript(call_id, turns, scenario)

        # Fetch recording
        rec_path = self._fetch_recording(call.sid, call_id)

        # Cleanup
        _calls.pop(actual_call_sid, None)
        _calls.pop(call.sid, None)
        _call_done_events.pop(sid, None)
        _call_done_events.pop(sid + "_sid", None)
        _call_done_events.pop(sid + "_done", None)

        flagged = self._flag(turns)

        return {
            "scenario_id": sid,
            "call_id": call_id,
            "call_sid": call.sid,
            "transcript_path": str(txt_path),
            "recording_path": str(rec_path) if rec_path else None,
            "turns": turns,
            "flagged_issues": flagged,
        }

    def _flag(self, turns):
        issues = []
        agent = " ".join(t["text"].lower() for t in turns if t["role"] == "agent")
        if sum(1 for t in turns if t["role"] == "agent") < 1:
            issues.append("Agent spoke fewer than 1 turn — possible connection issue")
        if any(d in agent for d in ["saturday", "sunday"]) and "schedul" in agent:
            issues.append("POTENTIAL BUG: agent may have scheduled a weekend appointment")
        return issues

    def _save_transcript(self, call_id, turns, scenario):
        data = {
            "call_id": call_id,
            "scenario_id": scenario["id"],
            "scenario_name": scenario["name"],
            "timestamp": datetime.now().isoformat(),
            "target_number": TARGET_NUMBER,
            "turns": turns,
        }
        Path(f"transcripts/{call_id}.json").write_text(
            json.dumps(data, indent=2), encoding="utf-8"
        )
        lines = [
            f"Call ID: {call_id}",
            f"Scenario: {scenario['name']} ({scenario['id']})",
            f"Number: {TARGET_NUMBER}",
            "=" * 60, "",
        ]
        for t in turns:
            who = "AGENT" if t["role"] == "agent" else "PATIENT"
            lines.append(f"[{t['timestamp']}] {who}: {t['text']}\n")
        path = Path(f"transcripts/{call_id}.txt")
        path.write_text("\n".join(lines), encoding="utf-8")
        log.info(f"Transcript: {path}")
        return path

    def _fetch_recording(self, call_sid, call_id):
        space = os.environ["SIGNALWIRE_SPACE_URL"].replace("https://", "").replace("http://", "").rstrip("/")
        out = Path(f"recordings/{call_id}.mp3")

        for attempt in range(12):
            try:
                recs = self.client.recordings.list(call_sid=call_sid, limit=1)
                if not recs:
                    log.info(f"No recording yet (attempt {attempt+1}/12), retrying...")
                    time.sleep(6)
                    continue

                uri = recs[0].uri.replace(".json", ".mp3")
                url = f"https://{space}{uri}"
                log.info(f"Fetching recording from: {url}")

                r = httpx.get(
                    url,
                    auth=(os.environ["SIGNALWIRE_PROJECT_ID"], os.environ["SIGNALWIRE_API_TOKEN"]),
                    timeout=30,
                    follow_redirects=True,
                )

                if r.status_code != 200:
                    log.warning(f"Recording fetch returned HTTP {r.status_code}, retrying...")
                    time.sleep(6)
                    continue

                content_type = r.headers.get("content-type", "")
                if "audio" not in content_type and "octet" not in content_type:
                    log.warning(f"Unexpected content-type '{content_type}', retrying...")
                    time.sleep(6)
                    continue

                if len(r.content) < 1000:
                    log.warning(f"Recording too small ({len(r.content)} bytes), retrying...")
                    time.sleep(6)
                    continue

                out.write_bytes(r.content)
                log.info(f"Recording: {out} ({len(r.content):,} bytes)")
                return out

            except Exception as e:
                log.warning(f"Recording fetch error: {e}, retrying...")
                time.sleep(6)

        log.error(f"Failed to fetch recording for {call_id} after all retries")
        return None


# ════════════════════════════ Orchestration ══════════════════════════════════
def start_server_thread():
    config = uvicorn.Config(app, host="0.0.0.0", port=SERVER_PORT, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    time.sleep(2)
    return server


def start_tunnel():
    from pyngrok import ngrok, conf
    token = os.environ.get("NGROK_AUTHTOKEN", "")
    if token:
        conf.get_default().auth_token = token
    tunnel = ngrok.connect(SERVER_PORT, "http")
    url = tunnel.public_url.replace("http://", "https://")
    os.environ["WS_PUBLIC_URL"] = url
    log.info(f"Public URL: {url}")
    return tunnel


async def main_async(scenarios, delay):
    driver = PatientDriver()
    reporter = BugReporter()
    for i, scenario in enumerate(scenarios):
        log.info("=" * 60)
        log.info(f"[{i+1}/{len(scenarios)}] {scenario['name']} ({scenario['id']})")
        log.info("=" * 60)
        try:
            result = await driver.run_scenario(scenario)
            reporter.add_result(result)
            if "error" not in result:
                log.info(f"Done: {result['transcript_path']}")
        except Exception as e:
            log.error(f"Failed {scenario['id']}: {e}", exc_info=True)
        if i < len(scenarios) - 1:
            log.info(f"Waiting {delay}s...")
            await asyncio.sleep(delay)
    log.info("Generating bug report...")
    reporter.write_report()
    log.info("All done. See reports/bug_report.md")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenarios", nargs="+")
    ap.add_argument("--count", type=int)
    ap.add_argument("--delay", type=int, default=35)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    all_scenarios = load_scenarios()
    if args.scenarios:
        scenarios = [s for s in all_scenarios if s["id"] in args.scenarios]
    else:
        scenarios = all_scenarios
    if args.count:
        scenarios = scenarios[:args.count]

    if args.dry_run:
        for s in scenarios:
            print(f"[{s['id']}] {s['name']} — {s['persona']['name']}, {s['persona']['age']}")
            print(f"   Goal: {s['goal']}\n")
        return

    if args.report:
        r = BugReporter()
        r.analyze_all_transcripts()
        r.write_report()
        return

    required = ["SIGNALWIRE_PROJECT_ID", "SIGNALWIRE_API_TOKEN", "SIGNALWIRE_SPACE_URL",
                "SIGNALWIRE_FROM_NUMBER", "OPENAI_API_KEY"]
    missing = [v for v in required if not os.getenv(v)]
    if missing:
        log.error(f"Missing env vars: {missing}")
        sys.exit(1)

    log.info(f"Loaded {len(scenarios)} scenario(s)")
    start_server_thread()
    tunnel = start_tunnel()

    try:
        asyncio.run(main_async(scenarios, args.delay))
    except KeyboardInterrupt:
        log.info("Interrupted")
    finally:
        try:
            from pyngrok import ngrok
            ngrok.kill()
        except Exception:
            pass


if __name__ == "__main__":
    main()