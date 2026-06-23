import os
import json
import base64
import asyncio
import logging
import audioop
import time
from datetime import datetime
from typing import Optional

import websockets
import websockets.server
import httpx
from openai import AsyncOpenAI

log = logging.getLogger(__name__)

DEEPGRAM_URL = "wss://api.deepgram.com/v1/listen"
DEEPGRAM_PARAMS = (
    "?model=nova-2-phonecall&language=en-US&punctuate=true"
    "&interim_results=true&endpointing=500&utterance_end_ms=1500&smart_format=true"
)
MIN_AGENT_WORDS = 3


class AudioStreamServer:
    def __init__(self, host="0.0.0.0", port=8765):
        self.host = host
        self.port = port
        self._on_session_ready = None

    async def start(self, on_session_ready):
        self._on_session_ready = on_session_ready
        async with websockets.serve(self._handle, self.host, self.port):
            log.info(f"WS server on ws://{self.host}:{self.port}")
            await asyncio.Future()

    async def _handle(self, websocket, path="/"):
        session = ConversationSession(websocket)
        if self._on_session_ready:
            await self._on_session_ready(session)
        await session._receive_twilio_frames()


class ConversationSession:
    def __init__(self, websocket):
        self.ws = websocket
        self.stream_sid = None
        self.call_id = None
        self._inbound_chunks = []
        self._outbound_queue = asyncio.Queue()
        self.turns = []
        self._current_agent_utterance = ""
        self._utterance_complete = asyncio.Event()
        self._dg_ws = None
        self.openai = AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"])

    async def _receive_twilio_frames(self):
        send_task = asyncio.create_task(self._send_twilio_frames())
        try:
            async for message in self.ws:
                try:
                    data = json.loads(message)
                except Exception:
                    continue
                event = data.get("event")
                if event == "start":
                    self.stream_sid = data["start"]["streamSid"]
                    params = data["start"].get("customParameters", {})
                    self.call_id = params.get("callId", "unknown")
                    log.info(f"Stream started: {self.stream_sid}")
                    asyncio.create_task(self._deepgram_session())
                elif event == "media":
                    chunk = base64.b64decode(data["media"]["payload"])
                    self._inbound_chunks.append(chunk)
                    if self._dg_ws and not self._dg_ws.closed:
                        try:
                            await self._dg_ws.send(chunk)
                        except Exception:
                            pass
                elif event == "stop":
                    break
        finally:
            send_task.cancel()

    async def _send_twilio_frames(self):
        while True:
            chunk = await self._outbound_queue.get()
            if chunk is None:
                break
            payload = base64.b64encode(chunk).decode()
            try:
                await self.ws.send(json.dumps({
                    "event": "media",
                    "streamSid": self.stream_sid,
                    "media": {"payload": payload},
                }))
            except Exception:
                break

    async def _deepgram_session(self):
        url = DEEPGRAM_URL + DEEPGRAM_PARAMS
        headers = {"Authorization": f"Token {os.environ['DEEPGRAM_API_KEY']}"}
        try:
            async with websockets.connect(url, extra_headers=headers) as dg_ws:
                self._dg_ws = dg_ws
                async for msg in dg_ws:
                    await self._handle_deepgram_message(json.loads(msg))
        except Exception as e:
            log.error(f"Deepgram error: {e}")

    async def _handle_deepgram_message(self, msg: dict):
        if msg.get("type") == "Results":
            alts = msg.get("channel", {}).get("alternatives", [{}])
            transcript = alts[0].get("transcript", "").strip()
            is_final = msg.get("is_final", False)
            speech_final = msg.get("speech_final", False)
            if transcript:
                self._current_agent_utterance = transcript
            if speech_final and self._current_agent_utterance:
                if len(self._current_agent_utterance.split()) >= MIN_AGENT_WORDS:
                    await self._on_agent_utterance(self._current_agent_utterance)
                self._current_agent_utterance = ""
        elif msg.get("type") == "UtteranceEnd":
            if self._current_agent_utterance:
                await self._on_agent_utterance(self._current_agent_utterance)
                self._current_agent_utterance = ""

    async def _on_agent_utterance(self, text: str):
        log.info(f"AGENT: {text}")
        self.turns.append({
            "role": "agent",
            "text": text,
            "timestamp": datetime.now().strftime("%H:%M:%S"),
        })
        self._utterance_complete.set()

    async def wait_for_agent(self, timeout=30.0) -> Optional[str]:
        self._utterance_complete.clear()
        try:
            await asyncio.wait_for(self._utterance_complete.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            log.warning("Timeout waiting for agent")
            return None
        agent_turns = [t for t in self.turns if t["role"] == "agent"]
        return agent_turns[-1]["text"] if agent_turns else None

    async def send_speech(self, text: str):
        log.info(f"PATIENT: {text}")
        self.turns.append({
            "role": "patient",
            "text": text,
            "timestamp": datetime.now().strftime("%H:%M:%S"),
        })
        async with self.openai.audio.speech.with_streaming_response.create(
            model="tts-1",
            voice="nova",
            input=text,
            response_format="pcm",
        ) as response:
            pcm_data = b""
            async for chunk in response.iter_bytes(chunk_size=4096):
                pcm_data += chunk

        pcm_8k = audioop.ratecv(pcm_data, 2, 1, 24000, 8000, None)[0]
        ulaw = audioop.lin2ulaw(pcm_8k, 2)
        frame_size = 160
        for i in range(0, len(ulaw), frame_size):
            await self._outbound_queue.put(ulaw[i:i+frame_size])
            await asyncio.sleep(0.02)

    async def hangup(self):
        await self._outbound_queue.put(None)
        if self._dg_ws:
            try:
                await self._dg_ws.close()
            except Exception:
                pass

    def get_raw_audio(self) -> bytes:
        return b"".join(self._inbound_chunks)
