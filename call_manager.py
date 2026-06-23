"""
CallManager — orchestrates outbound Twilio calls with bidirectional audio streaming.

Architecture:
  1. Twilio places an outbound call to the target number
  2. When answered, Twilio connects to our local WebSocket server (via ngrok tunnel)
  3. We stream μ-law audio in/out over the WebSocket in real time
  4. Deepgram transcribes inbound audio (what the agent says)
  5. OpenAI GPT-4o generates patient responses
  6. OpenAI TTS (or ElevenLabs) converts text → audio sent back to Twilio
  7. All audio is recorded locally; transcripts are saved as JSON + text
"""

import os
import json
import uuid
import time
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

import httpx
from twilio.rest import Client
from twilio.twiml.voice_response import VoiceResponse, Connect, Stream

log = logging.getLogger(__name__)

SAMPLE_RATE = 8000   # Twilio μ-law
CHANNELS = 1


class CallManager:
    """Manages the lifecycle of a single outbound AI patient call."""

    def __init__(self, target_number: str):
        self.target_number = target_number
        self.twilio = Client(
            os.environ["TWILIO_ACCOUNT_SID"],
            os.environ["TWILIO_AUTH_TOKEN"],
        )
        self.from_number = os.environ["TWILIO_PHONE_NUMBER"]
        self.ws_server_url = os.environ.get("WS_PUBLIC_URL", "")  # ngrok URL
        self.recordings_dir = Path("recordings")
        self.transcripts_dir = Path("transcripts")
        self.recordings_dir.mkdir(exist_ok=True)
        self.transcripts_dir.mkdir(exist_ok=True)

    def place_call(self, scenario_id: str, ws_path: str) -> dict:
        """Place an outbound call and return call metadata."""
        call_id = f"{scenario_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"

        # TwiML instructs Twilio to connect audio to our WS
        twiml = self._build_twiml(ws_path, call_id)

        log.info(f"Placing call to {self.target_number} from {self.from_number}")
        call = self.twilio.calls.create(
            to=self.target_number,
            from_=self.from_number,
            twiml=twiml,
            record=True,                    # Twilio-side recording as backup
            status_callback=None,
        )
        log.info(f"Call SID: {call.sid}")
        return {"call_sid": call.sid, "call_id": call_id}

    def _build_twiml(self, ws_path: str, call_id: str) -> str:
        """Generate TwiML to stream audio to our WebSocket endpoint."""
        response = VoiceResponse()
        connect = Connect()
        # Stream audio bidirectionally to our server
        stream = Stream(url=f"{self.ws_server_url}{ws_path}")
        stream.parameter(name="callId", value=call_id)
        connect.append(stream)
        response.append(connect)
        return str(response)

    def fetch_recording(self, call_sid: str, call_id: str) -> Optional[Path]:
        """Download the Twilio recording after call ends."""
        log.info(f"Fetching recording for call {call_sid}...")
        for attempt in range(10):
            recordings = self.twilio.recordings.list(call_sid=call_sid, limit=1)
            if recordings:
                rec = recordings[0]
                url = f"https://api.twilio.com{rec.uri.replace('.json', '.mp3')}"
                out_path = self.recordings_dir / f"{call_id}.mp3"
                resp = httpx.get(url, auth=(
                    os.environ["TWILIO_ACCOUNT_SID"],
                    os.environ["TWILIO_AUTH_TOKEN"],
                ))
                out_path.write_bytes(resp.content)
                log.info(f"Recording saved: {out_path}")
                return out_path
            log.info(f"Recording not ready (attempt {attempt+1}/10), waiting...")
            time.sleep(8)
        log.warning("Recording not available after retries")
        return None

    def save_transcript(self, call_id: str, turns: list, scenario: dict) -> Path:
        """Save conversation transcript as JSON and plain text."""
        ts = datetime.now().isoformat()
        data = {
            "call_id": call_id,
            "scenario_id": scenario["id"],
            "scenario_name": scenario["name"],
            "timestamp": ts,
            "target_number": self.target_number,
            "turns": turns,
        }
        json_path = self.transcripts_dir / f"{call_id}.json"
        txt_path = self.transcripts_dir / f"{call_id}.txt"

        json_path.write_text(json.dumps(data, indent=2))

        lines = [
            f"Call ID: {call_id}",
            f"Scenario: {scenario['name']} ({scenario['id']})",
            f"Date/Time: {ts}",
            f"Number: {self.target_number}",
            "=" * 60,
            "",
        ]
        for turn in turns:
            speaker = "AGENT" if turn["role"] == "agent" else "PATIENT"
            lines.append(f"[{turn['timestamp']}] {speaker}: {turn['text']}")
            lines.append("")

        txt_path.write_text("\n".join(lines))
        log.info(f"Transcript saved: {txt_path}")
        return txt_path
