# Architecture

## System Overview

The voice bot is built around **Twilio Media Streams** — a feature that exposes a call's raw audio
as a bidirectional WebSocket. This is the core enabling technology: rather than recording the call
and analyzing it after the fact, we process audio in real time, which lets the bot respond
naturally mid-conversation just like a real patient would.

### Why this architecture?

The central design decision was **real-time streaming vs. batch processing**. A batch approach
(wait for full recording → transcribe → respond) would produce robotic, slow conversations with
multi-second delays — dead giveaways that the caller isn't human, and useless for testing
conversational edge cases. Real-time streaming gives us sub-second turn latency, which makes the
patient persona far more convincing and enables proper stress testing of the agent's interruption
handling, rephrasing logic, and multi-turn coherence.

### Component breakdown

```
┌─────────────────────────────────────────────────────────────────┐
│                         run.py (launcher)                        │
│  Starts ngrok tunnel → uvicorn server → bot.py scenario runner   │
└──────────────┬──────────────────────────────────────────────────┘
               │
    ┌──────────▼──────────┐        ┌──────────────────────┐
    │   webhook_server.py  │◄──────►│    Twilio Platform    │
    │   (FastAPI/uvicorn)  │        │  (places outbound     │
    │                      │        │   call, streams audio) │
    │  POST /twiml/{id}    │        └──────────┬───────────┘
    │  WS   /ws/audio/{id} │                   │ call to
    └──────────┬───────────┘             +1-805-439-8008
               │                               │
    ┌──────────▼───────────────────────────────▼───────────┐
    │              audio_server.py (ConversationSession)     │
    │                                                        │
    │  Twilio μ-law PCM (8kHz) ──► Deepgram STT ──► text   │
    │                                     ↓                  │
    │  scenario_runner.py ◄────── agent utterance           │
    │         ↓                                              │
    │  GPT-4o (patient persona) ──► patient text            │
    │                                     ↓                  │
    │  OpenAI TTS (nova voice) ──► PCM ──► μ-law            │
    │                                     ↓                  │
    │  Twilio ◄──────────────── audio frames (20ms each)    │
    └────────────────────────────────────────────────────────┘
               │
    ┌──────────▼─────────────┐
    │      reporter.py        │
    │                         │
    │  Heuristic checks       │
    │  + GPT-4o deep analysis │
    │  → bug_report.md        │
    └─────────────────────────┘
```

**Twilio** places the outbound call and, when answered, connects the call's audio to our local
WebSocket server (reachable via ngrok). Audio arrives as base64-encoded μ-law PCM at 8kHz — the
standard telephony codec. We send audio back in the same format.

**Deepgram** handles speech-to-text for the agent's side of the conversation. We chose Deepgram
over OpenAI Whisper for this because Deepgram offers a true streaming WebSocket API with
low-latency interim transcripts and `speech_final` events that signal when an utterance is
complete. Whisper's API is file-based, requiring buffering before transcription, which adds
seconds of latency — unacceptable for real-time conversation driving. Deepgram's `nova-2-phonecall`
model is also specifically trained on telephone audio (narrow-band, 8kHz), giving better accuracy
on the lower-quality audio you get from PSTN calls.

**GPT-4o** serves as the patient's brain. Each time the agent finishes speaking, we feed the
agent's text plus conversation history into GPT-4o with a detailed system prompt that defines the
patient's persona, goal, emotional state, and specific edge cases to probe. The model generates
the next patient utterance (capped at 200 tokens to keep responses phone-appropriate — brief,
conversational). We chose GPT-4o over GPT-3.5 because the persona fidelity is noticeably better:
GPT-4o maintains character consistency across long conversations and handles nuanced scenarios
(the rambling elderly patient, the confused wrong-number caller) more convincingly.

**OpenAI TTS** converts the patient's text response to speech. We use the `nova` voice (warm,
natural female) at the `tts-1` model tier. The audio comes back as 24kHz signed PCM, which we
downsample to 8kHz and convert to μ-law before sending to Twilio. We pace the audio in 20ms
frames to match Twilio's expected stream format.

**Bug analysis** runs in two passes. First, heuristic checks flag obvious issues immediately after
each call (weekend scheduling confirmations, missing ID collection before booking, abrupt hangups,
wall-of-text responses). Second, a GPT-4o prompt analyzes the full transcript for subtler issues:
inappropriate medical advice, unsafe escalation failures, poor conversational flow, misleading
information. This two-pass approach catches both clear-cut bugs (heuristics are fast and reliable
for known patterns) and emergent issues the rules wouldn't anticipate (GPT-4o catches context-
dependent problems that require understanding the full conversation arc).

### Key design tradeoffs

**ngrok for tunneling** — For a submission context, ngrok is the simplest path to making
localhost reachable by Twilio. A production deployment would use a fixed-IP server or a cloud
function, but ngrok eliminates setup friction and has no meaningful cost at this call volume.

**Single-call parallelism** — Calls run sequentially with a configurable delay between them
(default 35s). Parallel calls are technically feasible but add complexity in WebSocket session
routing and risk hitting Twilio concurrent call limits on a new account. Sequential also makes
logs and recordings easier to match to scenarios.

**Patient-side audio synthesis** — We use TTS for the patient's voice rather than pre-recording
audio clips. This makes the system fully dynamic: scenarios can be updated or expanded without
re-recording, and the patient's phrasing adapts naturally to what the agent says rather than
following a fixed script.
