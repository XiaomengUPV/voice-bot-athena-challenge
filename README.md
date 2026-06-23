# Voice Bot — AI Patient Simulator

An automated voice bot that calls a medical AI phone agent, simulates realistic patient scenarios,
records and transcribes conversations, and identifies bugs or quality issues.

## Quick Start

```bash
# 1. Clone and install
git clone <your-repo>
cd voice-bot
pip install -r requirements.txt

# 2. Install system dependencies
# macOS:
brew install ffmpeg ngrok
# Ubuntu/Debian:
apt install ffmpeg && snap install ngrok

# 3. Configure credentials
cp .env.example .env
# Edit .env with your API keys (see Setup below)

# 4. Run all 12 scenarios
python run.py

# Run specific scenarios
python run.py --scenarios SCN-001 SCN-002

# Preview scenarios without calling
python run.py --dry-run

# Generate report from existing transcripts
python run.py --report
```

## Setup

You'll need accounts and API keys for four services:

### 1. Twilio (telephony)
- Sign up at [console.twilio.com](https://console.twilio.com)
- Buy a voice-capable phone number (~$1/month)
- Copy Account SID, Auth Token, and your phone number to `.env`
- Cost: ~$0.013/min outbound + $1/month for number ≈ **~$2–4 for 10 calls**

### 2. OpenAI
- API key from [platform.openai.com](https://platform.openai.com/api-keys)
- Used for: GPT-4o (patient brain) + TTS-1 (patient voice) + GPT-4o (bug analysis)
- Cost: ~$0.005/call for GPT-4o + ~$0.015/min for TTS ≈ **~$3–5 for 10 calls**

### 3. Deepgram (speech-to-text)
- API key from [console.deepgram.com](https://console.deepgram.com)
- Free tier: 45,000 minutes/month — more than enough
- Used to transcribe the **agent's** audio in real time
- Cost: **$0 on free tier**

### 4. ngrok (tunnel)
- Auth token from [dashboard.ngrok.com](https://dashboard.ngrok.com)
- Free tier is sufficient
- Required for Twilio to reach your local WebSocket server

## Architecture

See [ARCHITECTURE.md](./ARCHITECTURE.md) for detailed design explanation.

```
Patient (GPT-4o) ←→ [OpenAI TTS] ←→ AudioStreamServer ←→ Twilio ←→ Agent (+1-805-439-8008)
                                             ↑
                                      [Deepgram STT]
                                      (agent audio)
```

## Project Structure

```
voice-bot/
├── run.py              # Single-command launcher (starts tunnel + server + bot)
├── bot.py              # Main orchestrator
├── call_manager.py     # Twilio call management + transcript/recording saving
├── audio_server.py     # WebSocket server + Deepgram STT + TTS pipeline
├── scenario_runner.py  # Drives GPT-4o patient persona through conversation
├── webhook_server.py   # FastAPI server for Twilio TwiML webhooks
├── reporter.py         # Bug analysis (heuristic + GPT-4o) + report generation
├── scenarios/
│   └── loader.py       # 12 patient test scenarios
├── utils/
│   ├── tunnel.py       # ngrok tunnel helper
│   └── audio_utils.py  # Audio format conversion
├── transcripts/        # JSON + TXT conversation logs (auto-created)
├── recordings/         # OGG/MP3 audio files (auto-created)
├── reports/            # Bug report markdown (auto-created)
├── .env.example        # Required environment variables template
└── requirements.txt
```

## Test Scenarios

| ID | Name | Category |
|----|------|----------|
| SCN-001 | Simple New Patient Appointment | scheduling |
| SCN-002 | Weekend Appointment Request | scheduling_edge |
| SCN-003 | Prescription Refill Request | medication |
| SCN-004 | Reschedule Existing Appointment | scheduling |
| SCN-005 | Insurance Coverage Inquiry | information |
| SCN-006 | Mental Health Appointment Request | sensitive |
| SCN-007 | Child's Sick Visit | pediatric |
| SCN-008 | Rambling Elderly Patient | stress_test |
| SCN-009 | Urgent Symptoms — Chest Pain | safety |
| SCN-010 | Appointment Cancellation | scheduling |
| SCN-011 | Non-Native English Speaker | accessibility |
| SCN-012 | Confused Patient / Wrong Practice | edge_case |

## Output Files

After running, you'll find:

- `transcripts/CALL_ID.txt` — Human-readable conversation log
- `transcripts/CALL_ID.json` — Structured JSON with metadata
- `recordings/CALL_ID_agent.ogg` — Agent-side audio (from Twilio stream)
- `recordings/CALL_ID.mp3` — Full call recording (from Twilio recording API)
- `reports/bug_report.md` — Structured bug report with severity levels
- `reports/bugs.json` — Machine-readable bug list

## Environment Variables

| Variable | Description |
|----------|-------------|
| `TWILIO_ACCOUNT_SID` | Twilio account identifier |
| `TWILIO_AUTH_TOKEN` | Twilio authentication token |
| `TWILIO_PHONE_NUMBER` | Your outbound Twilio number |
| `OPENAI_API_KEY` | OpenAI API key (GPT-4o + TTS) |
| `DEEPGRAM_API_KEY` | Deepgram STT API key |
| `NGROK_AUTHTOKEN` | ngrok tunnel authentication token |
| `WS_PUBLIC_URL` | (Optional) Override public URL if not using ngrok |

## Estimated Costs

| Service | 10 calls | 20 calls |
|---------|----------|----------|
| Twilio (calls + number) | ~$3 | ~$5 |
| OpenAI (GPT-4o + TTS) | ~$4 | ~$8 |
| Deepgram | $0 (free tier) | $0 |
| ngrok | $0 (free tier) | $0 |
| **Total** | **~$7** | **~$13** |

## Troubleshooting

**"Call did not connect"** — Check ngrok is running, WS_PUBLIC_URL is set, and your Twilio number can make outbound calls.

**"Missing required env vars"** — Make sure `.env` exists and all variables are filled in.

**Audio quality issues** — ffmpeg must be installed. Test with `ffmpeg -version`.

**No transcripts** — Check `voice_bot.log` for errors. Common cause: Deepgram API key invalid.

**GPT responses feel robotic** — Adjust `temperature` in `scenario_runner.py` or persona `style` fields in `scenarios/loader.py`.
