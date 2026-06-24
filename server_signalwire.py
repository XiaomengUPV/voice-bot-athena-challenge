"""
server_signalwire.py — Unified single-process voice bot (SignalWire telephony).

This replaces the fragmented bot.py + webhook_server.py + audio_server.py + run.py
multi-process design with ONE process that:

  1. Runs a FastAPI/uvicorn server (LaML webhook + SignalWire WebSocket endpoint)
  2. Starts an ngrok tunnel pointing at that server
  3. Places the outbound SignalWire call
  4. Drives the GPT-4o patient conversation in the SAME event loop
  5. Saves transcript + audio, then analyzes for bugs

Run:
  python server_signalwire.py --scenarios SCN-001 --count 1
  python server_signalwire.py                      # all scenarios
  python server_signalwire.py --dry-run
  python server_signalwire.py --report

Requires these env vars (in .env):
  SIGNALWIRE_PROJECT_ID, SIGNALWIRE_API_TOKEN, SIGNALWIRE_SPACE_URL,
  SIGNALWIRE_FROM_NUMBER, OPENAI_API_KEY, DEEPGRAM_API_KEY, NGROK_AUTHTOKEN
"""

import os
import sys
import json
import time
import base64
import asyncio
import logging
import argparse
import audioop
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

# Windows event loop fix (must be before any loop is created)
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import uvicorn
import httpx
import websockets
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
from fastapi.responses import Response
from openai import OpenAI, AsyncOpenAI
# SignalWire's compatibility API is Twilio-shaped. The REST client places calls;
# the LaML VoiceResponse builds the call-control XML (equivalent to TwiML).
from signalwire.rest import Client as SignalWireClient
from signalwire.voice_response import VoiceResponse, Connect, Stream

from scenarios.loader import load_scenarios
from reporter import BugReporter

load_dotenv()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler("voice_bot.log", encoding="utf-8")],
)
log = logging.getLogger("voicebot")
# Quiet noisy libraries
logging.getLogger("uvicorn").setLevel(logging.WARNING)
logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
logging.getLogger("websockets").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)

TARGET_NUMBER = "+18054398008"
SERVER_PORT = 8080
GPT_MODEL = "gpt-4o"
MAX_TURNS = 20

DEEPGRAM_URL = "wss://api.deepgram.com/v1/listen"
DEEPGRAM_PARAMS = (
    "?model=nova-2-phonecall&language=en-US&punctuate=true"
    "&interim_results=true&endpointing=500&utterance_end_ms=1500&smart_format=true"
)
MIN_AGENT_WORDS = 2

# ───────────────────────── Global session registry ─────────────────────────
# Maps scenario_id → ConversationSession once the SignalWire WS connects.
_sessions: dict = {}
_session_events: dict = {}   # scenario_id → asyncio.Event


# ════════════════════════════ Conversation Session ═══════════════════════════
class ConversationSession:
    """Handles one call's audio pipeline + transcript."""

    def __init__(self, websocket: WebSocket, scenario_id: str):
        self.ws = websocket
        self.scenario_id = scenario_id
        self.stream_sid: Optional[str] = None
        self.call_id: Optional[str] = None
        self._inbound_chunks: list = []
        self._outbound_queue: asyncio.Queue = asyncio.Queue()
        self.turns: list = []
        self._current_agent_utterance = ""
        self._utterance_complete = asyncio.Event()
        self._dg_ws = None
        self._stopped = False
        self.openai = AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"])

    async def pump(self):
        """Receive SignalWire media frames + run the send loop concurrently."""
        send_task = asyncio.create_task(self._send_loop())
        self._tracks_seen = set()
        try:
            while True:
                message = await self.ws.receive_text()
                try:
                    data = json.loads(message)
                except Exception:
                    continue
                event = data.get("event")
                if event == "connected":
                    log.info("WS connected event received")
                elif event == "start":
                    start = data.get("start", {})
                    self.stream_sid = start.get("streamSid")
                    params = start.get("customParameters", {})
                    self.call_id = params.get("callId", self.scenario_id)
                    # Log the media format SignalWire negotiated, for debugging
                    log.info(f"Stream started ({self.call_id}) | mediaFormat={start.get('mediaFormat')} tracks={start.get('tracks')}")
                    asyncio.create_task(self._deepgram_session())
                elif event == "media":
                    media = data.get("media", {})
                    track = media.get("track", "?")
                    # Diagnostic: log the first frame of EACH distinct track we receive
                    if track not in self._tracks_seen:
                        self._tracks_seen.add(track)
                        log.info(f"Media frame on NEW track='{track}' keys={list(media.keys())}")
                    payload = media.get("payload")
                    if not payload:
                        continue
                    chunk = base64.b64decode(payload)
                    self._inbound_chunks.append(chunk)
                    if self._dg_ws and not getattr(self._dg_ws, "closed", False):
                        try:
                            await self._dg_ws.send(chunk)
                        except Exception:
                            pass
                elif event == "stop":
                    break
        except WebSocketDisconnect:
            pass
        except Exception as e:
            log.warning(f"pump ended: {e}")
        finally:
            self._stopped = True
            log.info(f"Media summary: {len(self._inbound_chunks)} frames received, tracks seen: {self._tracks_seen or 'NONE'}")
            send_task.cancel()

    async def _send_loop(self):
        while True:
            chunk = await self._outbound_queue.get()
            if chunk is None:
                break
            try:
                await self.ws.send_text(json.dumps({
                    "event": "media",
                    "streamSid": self.stream_sid,
                    "media": {"payload": base64.b64encode(chunk).decode()},
                }))
            except Exception:
                break

    async def _deepgram_session(self):
        url = DEEPGRAM_URL + DEEPGRAM_PARAMS
        headers = {"Authorization": f"Token {os.environ['DEEPGRAM_API_KEY']}"}
        # websockets >=14 renamed `extra_headers` to `additional_headers`.
        # Await-time fallback handles either version.
        try:
            try:
                dg_ws = await websockets.connect(url, additional_headers=headers)
            except TypeError:
                dg_ws = await websockets.connect(url, extra_headers=headers)
            self._dg_ws = dg_ws
            try:
                async for msg in dg_ws:
                    await self._handle_dg(json.loads(msg))
            finally:
                await dg_ws.close()
        except Exception as e:
            log.error(f"Deepgram error: {e}")

    async def _handle_dg(self, msg: dict):
        mtype = msg.get("type")
        if mtype == "Results":
            alts = msg.get("channel", {}).get("alternatives", [{}])
            transcript = alts[0].get("transcript", "").strip()
            if transcript:
                self._current_agent_utterance = transcript
            if msg.get("speech_final") and self._current_agent_utterance:
                if len(self._current_agent_utterance.split()) >= MIN_AGENT_WORDS:
                    await self._record_agent(self._current_agent_utterance)
                self._current_agent_utterance = ""
        elif mtype == "UtteranceEnd":
            if self._current_agent_utterance:
                await self._record_agent(self._current_agent_utterance)
                self._current_agent_utterance = ""

    async def _record_agent(self, text: str):
        log.info(f"AGENT: {text}")
        self.turns.append({
            "role": "agent", "text": text,
            "timestamp": datetime.now().strftime("%H:%M:%S"),
        })
        self._utterance_complete.set()

    async def wait_for_agent(self, timeout=30.0) -> Optional[str]:
        self._utterance_complete.clear()
        try:
            await asyncio.wait_for(self._utterance_complete.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        agent_turns = [t for t in self.turns if t["role"] == "agent"]
        return agent_turns[-1]["text"] if agent_turns else None

    async def send_speech(self, text: str):
        log.info(f"PATIENT: {text}")
        self.turns.append({
            "role": "patient", "text": text,
            "timestamp": datetime.now().strftime("%H:%M:%S"),
        })
        async with self.openai.audio.speech.with_streaming_response.create(
            model="tts-1", voice="nova", input=text, response_format="pcm",
        ) as response:
            pcm = b""
            async for c in response.iter_bytes(chunk_size=4096):
                pcm += c
        pcm_8k = audioop.ratecv(pcm, 2, 1, 24000, 8000, None)[0]
        ulaw = audioop.lin2ulaw(pcm_8k, 2)
        for i in range(0, len(ulaw), 160):
            await self._outbound_queue.put(ulaw[i:i+160])
            await asyncio.sleep(0.02)

    async def hangup(self):
        await self._outbound_queue.put(None)
        if self._dg_ws:
            try:
                await self._dg_ws.close()
            except Exception:
                pass

    def raw_audio(self) -> bytes:
        return b"".join(self._inbound_chunks)


# ════════════════════════════ FastAPI app ═══════════════════════════════════
app = FastAPI()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/twiml/{scenario_id}")
async def twiml(scenario_id: str, request: Request):
    public = os.environ.get("WS_PUBLIC_URL", "")
    ws_base = public.replace("https://", "wss://").replace("http://", "ws://")
    call_id = request.query_params.get("call_id", scenario_id)
    resp = VoiceResponse()
    connect = Connect()
    # Default bidirectional stream sends both tracks. Our TTS plays to the agent
    # (outbound), and the agent's voice comes back to us (inbound) for transcription.
    stream = Stream(url=f"{ws_base}/ws/{scenario_id}")
    stream.parameter(name="callId", value=call_id)
    connect.append(stream)
    resp.append(connect)
    return Response(content=str(resp), media_type="text/xml")


@app.websocket("/ws/{scenario_id}")
async def ws_audio(websocket: WebSocket, scenario_id: str):
    await websocket.accept()
    session = ConversationSession(websocket, scenario_id)
    _sessions[scenario_id] = session
    if scenario_id in _session_events:
        _session_events[scenario_id].set()
    await session.pump()


# ════════════════════════════ Conversation driver ═══════════════════════════
class PatientDriver:
    def __init__(self):
        self.openai = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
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
        _session_events[sid] = asyncio.Event()

        public = os.environ["WS_PUBLIC_URL"]
        twiml_url = f"{public}/twiml/{sid}?call_id={call_id}"

        log.info(f"Placing call to {TARGET_NUMBER}...")
        call = self.client.calls.create(
            to=TARGET_NUMBER, from_=self.from_number,
            url=twiml_url, method="POST", record=True,
        )
        log.info(f"Call SID: {call.sid}")

        log.info("Waiting for call to connect...")
        try:
            await asyncio.wait_for(_session_events[sid].wait(), timeout=60)
        except asyncio.TimeoutError:
            log.error("Call never connected")
            return {"scenario_id": sid, "error": "no_connect"}

        session = _sessions[sid]
        session.call_id = call_id

        await self._converse(session, scenario)

        txt_path = self._save_transcript(call_id, session, scenario)
        audio_path = await self._save_audio(session, call_id)
        await session.hangup()
        await asyncio.sleep(1)

        rec_path = self._fetch_recording(call.sid, call_id)

        _sessions.pop(sid, None)
        _session_events.pop(sid, None)

        return {
            "scenario_id": sid, "call_id": call_id, "call_sid": call.sid,
            "transcript_path": str(txt_path),
            "audio_path": str(audio_path) if audio_path else None,
            "recording_path": str(rec_path) if rec_path else None,
            "turns": session.turns,
            "flagged_issues": self._flag(session.turns),
        }

    async def _converse(self, session, scenario):
        system = self._prompt(scenario)
        history = []
        count = 0
        agent_text = await session.wait_for_agent(timeout=30) or "(silence)"

        while count < MAX_TURNS:
            history.append({"role": "user", "content": f"Agent said: {agent_text}"})
            reply = self.openai.chat.completions.create(
                model=GPT_MODEL,
                messages=[{"role": "system", "content": system}] + history,
                max_tokens=200, temperature=0.7,
            ).choices[0].message.content.strip()
            history.append({"role": "assistant", "content": reply})

            if "[END_CALL]" in reply:
                farewell = reply.replace("[END_CALL]", "").strip()
                if farewell:
                    await session.send_speech(farewell)
                    await asyncio.sleep(2)
                break

            await session.send_speech(reply)
            count += 1
            await asyncio.sleep(0.5)
            agent_text = await session.wait_for_agent(timeout=25)
            if not agent_text:
                break
        log.info(f"Conversation done ({count} patient turns)")

    def _prompt(self, scenario):
        p = scenario["persona"]
        edges = "\n".join(f"- {e}" for e in scenario.get("edge_cases", []))
        return f"""You are roleplaying as a patient calling a medical AI phone assistant.

PERSONA: {p['name']}, age {p['age']}. {p.get('background','')}
Speaking style: {p.get('style','conversational')}. Emotion: {p.get('emotion','calm')}.

GOAL: {scenario['goal']}

EDGE CASES TO PROBE:
{edges}

RULES:
1. Keep responses SHORT - 1-3 sentences, like a real phone call.
2. Push back if the agent is wrong or vague.
3. Never break character or mention being an AI.
4. Append [END_CALL] when your goal is met or the call naturally ends.
5. Invent plausible details if asked (DOB, address, etc.)."""

    def _flag(self, turns):
        issues = []
        agent = " ".join(t["text"].lower() for t in turns if t["role"] == "agent")
        if sum(1 for t in turns if t["role"] == "agent") < 2:
            issues.append("Agent spoke fewer than 2 turns")
        if any(d in agent for d in ["saturday", "sunday"]) and "schedul" in agent:
            issues.append("POTENTIAL BUG: agent may have scheduled a weekend appointment")
        return issues

    def _save_transcript(self, call_id, session, scenario):
        data = {
            "call_id": call_id, "scenario_id": scenario["id"],
            "scenario_name": scenario["name"],
            "timestamp": datetime.now().isoformat(),
            "target_number": TARGET_NUMBER, "turns": session.turns,
        }
        Path(f"transcripts/{call_id}.json").write_text(
            json.dumps(data, indent=2), encoding="utf-8")
        lines = [f"Call ID: {call_id}",
                 f"Scenario: {scenario['name']} ({scenario['id']})",
                 f"Number: {TARGET_NUMBER}", "=" * 60, ""]
        for t in session.turns:
            who = "AGENT" if t["role"] == "agent" else "PATIENT"
            lines.append(f"[{t['timestamp']}] {who}: {t['text']}\n")
        path = Path(f"transcripts/{call_id}.txt")
        path.write_text("\n".join(lines), encoding="utf-8")
        log.info(f"Transcript: {path}")
        return path

    async def _save_audio(self, session, call_id):
        raw = session.raw_audio()
        if not raw:
            return None
        out = Path(f"recordings/{call_id}_agent.ogg")
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-y", "-f", "mulaw", "-ar", "8000", "-ac", "1",
                "-i", "pipe:0", "-c:a", "libvorbis", str(out),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.communicate(input=raw)
            if proc.returncode == 0:
                return out
        except Exception as e:
            log.warning(f"audio save failed: {e}")
        return None

    def _fetch_recording(self, call_sid, call_id):
        space = os.environ["SIGNALWIRE_SPACE_URL"].replace("https://", "").replace("http://", "").rstrip("/")
        out = Path(f"recordings/{call_id}.mp3")
        
        for attempt in range(12):  # up to ~72 seconds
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

                if len(r.content) < 1000:  # less than 1KB is definitely wrong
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

# ════════════════════════════ Orchestration ═════════════════════════════════
def start_server_thread():
    """Run uvicorn in a background thread."""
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
    return url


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
                "SIGNALWIRE_FROM_NUMBER", "OPENAI_API_KEY", "DEEPGRAM_API_KEY"]
    missing = [v for v in required if not os.getenv(v)]
    if missing:
        log.error(f"Missing env vars: {missing}")
        sys.exit(1)

    log.info(f"Loaded {len(scenarios)} scenario(s)")
    start_server_thread()
    start_tunnel()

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