# VoiceBotFull — Pretty Good AI Engineer Assessment

An automated voice bot that calls a medical AI phone assistant, simulates realistic patient scenarios, records and transcribes conversations, and identifies bugs in the agent's responses.

---

## Quick Start

### 1. Clone the repo

```bash
git clone https://github.com/YOUR_USERNAME/VoiceBotFull.git
cd VoiceBotFull
```

### 2. Create and activate a virtual environment

```bash
python -m venv .venv

# Windows
.venv\Scripts\activate

# macOS/Linux
source .venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Set up environment variables

```bash
cp .env.example .env
```

Edit `.env` and fill in all required values (see [Environment Variables](#environment-variables) below).

### 5. Install ffmpeg (required for audio conversion)

- **Windows:** Download from [ffmpeg.org](https://ffmpeg.org/download.html) and add to PATH
- **macOS:** `brew install ffmpeg`
- **Linux:** `sudo apt install ffmpeg`

### 6. Run all scenarios (single command)

```bash
python server_signalwire.py
```

---

## Usage

```bash
# Run all scenarios
python server_signalwire.py

# Run specific scenarios
python server_signalwire.py --scenarios SCN-001 SCN-002 SCN-003

# Run a single scenario
python server_signalwire.py --scenarios SCN-001 --count 1

# Preview scenarios without calling
python server_signalwire.py --dry-run

# Regenerate bug report from existing transcripts
python server_signalwire.py --report

# Set delay between calls (default: 35 seconds)
python server_signalwire.py --delay 60
```

---

## Environment Variables

Copy `.env.example` to `.env` and fill in the values:

| Variable | Description |
|---|---|
| `SIGNALWIRE_PROJECT_ID` | Your SignalWire Project ID |
| `SIGNALWIRE_API_TOKEN` | Your SignalWire API Token |
| `SIGNALWIRE_SPACE_URL` | Your SignalWire Space URL (e.g. `https://yourspace.signalwire.com`) |
| `SIGNALWIRE_FROM_NUMBER` | Your SignalWire phone number in E.164 format (e.g. `+15551234567`) |
| `OPENAI_API_KEY` | Your OpenAI API key (used for GPT-4o conversation + TTS) |
| `DEEPGRAM_API_KEY` | Your Deepgram API key (used for real-time transcription) |
| `NGROK_AUTHTOKEN` | Your ngrok auth token (used for public webhook tunnel) |

> **Never commit your `.env` file.** It is listed in `.gitignore`.

---

## Project Structure

```
VoiceBotFull/
├── server_signalwire.py      # Main entry point — unified single-process bot
├── scenarios/
│   └── loader.py             # Loads scenario definitions
├── reporter.py               # Bug report generator
├── transcripts/              # Saved conversation transcripts (.txt + .json)
├── recordings/               # Saved call recordings (.mp3)
├── reports/
│   └── bug_report.md         # Auto-generated bug report
├── .env.example              # Required environment variable template
├── requirements.txt          # Python dependencies
├── ARCHITECTURE.md           # System design and decisions
└── README.md                 # This file
```

---

## Test Scenarios

The bot covers 12 diverse scenarios:

| ID | Scenario |
|---|---|
| SCN-001 | New patient appointment scheduling |
| SCN-002 | Appointment rescheduling |
| SCN-003 | Appointment cancellation |
| SCN-004 | Medication refill request |
| SCN-005 | Office hours inquiry |
| SCN-006 | Insurance coverage question |
| SCN-007 | Weekend appointment edge case |
| SCN-008 | Urgent/same-day appointment |
| SCN-009 | Multiple questions in one call |
| SCN-010 | Interrupted/unclear speech |
| SCN-011 | Unusual/edge case scenario |
| SCN-012 | Location and directions inquiry |

---

## Outputs

After running, you will find:

- `transcripts/` — Full conversation logs in `.txt` and `.json` format
- `recordings/` — MP3 audio recordings of each call
- `reports/bug_report.md` — Identified bugs and quality issues

---

## Requirements

- Python 3.9+
- ffmpeg (for audio conversion)
- SignalWire account with a phone number
- OpenAI API key
- Deepgram API key
- ngrok account (free tier works)
