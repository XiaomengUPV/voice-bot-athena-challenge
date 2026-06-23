"""
webhook_server.py — FastAPI server that serves TwiML and routes Twilio WebSocket streams.

Twilio requires an HTTP endpoint to fetch TwiML instructions when a call connects.
This server also hosts the WebSocket endpoint that Twilio streams audio to.

Run alongside bot.py:
  uvicorn webhook_server:app --port 8080
"""

import os
import asyncio
import logging
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
from fastapi.responses import Response
from twilio.twiml.voice_response import VoiceResponse, Connect, Stream

log = logging.getLogger(__name__)
app = FastAPI(title="Voice Bot Webhook Server")

# Active sessions: call_id → ConversationSession
_active_sessions: dict = {}
_session_ready: dict = {}   # call_id → asyncio.Event


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/twiml/{scenario_id}")
async def twiml_endpoint(scenario_id: str, request: Request):
    """
    Twilio calls this URL when the outbound call is answered.
    We return TwiML that instructs Twilio to stream audio to our WS endpoint.
    """
    ws_url = os.environ.get("WS_PUBLIC_URL", "")
    if not ws_url:
        return Response(content="<Response><Say>Configuration error.</Say></Response>",
                        media_type="text/xml")

    # Build WebSocket URL (wss://)
    ws_base = ws_url.replace("https://", "wss://").replace("http://", "ws://")

    response = VoiceResponse()
    connect = Connect()
    stream = Stream(url=f"{ws_base}/ws/audio/{scenario_id}")
    connect.append(stream)
    response.append(connect)

    return Response(content=str(response), media_type="text/xml")


@app.websocket("/ws/audio/{scenario_id}")
async def websocket_audio(websocket: WebSocket, scenario_id: str):
    """WebSocket endpoint for Twilio bidirectional audio stream."""
    await websocket.accept()
    log.info(f"WS connected for scenario: {scenario_id}")

    from audio_server import ConversationSession
    session = ConversationSession(websocket)

    # Register and signal readiness
    if scenario_id in _session_ready:
        _active_sessions[scenario_id] = session
        _session_ready[scenario_id].set()

    try:
        await session._receive_twilio_frames()
    except WebSocketDisconnect:
        log.info(f"WS disconnected for {scenario_id}")
    finally:
        if scenario_id in _active_sessions:
            del _active_sessions[scenario_id]


def register_scenario(scenario_id: str) -> asyncio.Event:
    """Register a scenario to receive its session when the WS connects."""
    event = asyncio.Event()
    _session_ready[scenario_id] = event
    return event


def get_session(scenario_id: str):
    return _active_sessions.get(scenario_id)
