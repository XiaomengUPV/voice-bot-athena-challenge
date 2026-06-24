#!/usr/bin/env node
/**
 * test_call.js — Place a single outbound SignalWire call that speaks a test message.
 *
 * SignalWire's "compatibility" API is Twilio-compatible, so this uses the
 * @signalwire/compatibility-api client. The call is created with inline TwiML
 * (LaML) that uses <Say> to speak a sentence, then hangs up.
 *
 * SETUP
 *   npm install @signalwire/compatibility-api dotenv
 *
 * Create a .env file next to this script:
 *   SIGNALWIRE_PROJECT_ID=your-project-id
 *   SIGNALWIRE_API_TOKEN=your-api-token
 *   SIGNALWIRE_SPACE_URL=your-space.signalwire.com   (no https://, no trailing slash)
 *   SIGNALWIRE_FROM_NUMBER=+1XXXXXXXXXX               (the number you purchased)
 *   TEST_TO_NUMBER=+1XXXXXXXXXX                       (your cellphone)
 *
 * RUN
 *   node test_call.js
 */

require("dotenv").config();
const { RestClient } = require("@signalwire/compatibility-api");

// ── 1. Load and validate configuration ──────────────────────────────────────
const PROJECT_ID = process.env.SIGNALWIRE_PROJECT_ID;
const API_TOKEN = process.env.SIGNALWIRE_API_TOKEN;
const SPACE_URL = process.env.SIGNALWIRE_SPACE_URL;
const FROM_NUMBER = process.env.SIGNALWIRE_FROM_NUMBER;
const TO_NUMBER = process.env.TEST_TO_NUMBER;

const required = {
  SIGNALWIRE_PROJECT_ID: PROJECT_ID,
  SIGNALWIRE_API_TOKEN: API_TOKEN,
  SIGNALWIRE_SPACE_URL: SPACE_URL,
  SIGNALWIRE_FROM_NUMBER: FROM_NUMBER,
  TEST_TO_NUMBER: TO_NUMBER,
};

const missing = Object.entries(required)
  .filter(([, value]) => !value)
  .map(([name]) => name);

if (missing.length > 0) {
  console.error("Missing required environment variables:");
  missing.forEach((name) => console.error(`  - ${name}`));
  console.error("\nAdd them to a .env file next to this script. See the header for the format.");
  process.exit(1);
}

// Normalize SPACE_URL in case the user pasted a full URL or a trailing slash.
const normalizedSpaceUrl = SPACE_URL.replace(/^https?:\/\//, "").replace(/\/+$/, "");

// ── 2. Build the LaML (TwiML-compatible) the call will execute ───────────────
// Inline XML avoids needing a public webhook URL just to speak one sentence.
const laml = `<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Say voice="alice">Hello, this is a SignalWire test.</Say>
  <Pause length="1"/>
  <Hangup/>
</Response>`;

// ── 3. Create the client and place the call ──────────────────────────────────
const client = RestClient(PROJECT_ID, API_TOKEN, { signalwireSpaceUrl: normalizedSpaceUrl });

async function main() {
  console.log(`Placing test call from ${FROM_NUMBER} to ${TO_NUMBER} ...`);
  try {
    const call = await client.calls.create({
      from: FROM_NUMBER,
      to: TO_NUMBER,
      twiml: laml,
    });
    console.log("Call created successfully.");
    console.log(`  Call SID: ${call.sid}`);
    console.log(`  Status:   ${call.status}`);
    console.log("\nYour phone should ring shortly and speak the test message.");
  } catch (err) {
    console.error("\nFailed to place the call.");
    console.error(`  Message: ${err && err.message ? err.message : err}`);
    if (err && err.code) console.error(`  Code:    ${err.code}`);
    if (err && err.status) console.error(`  HTTP:    ${err.status}`);
    console.error(
      "\nCommon causes:\n" +
      "  - Account not yet enabled for outbound calls (verification pending)\n" +
      "  - FROM number not owned/verified on this SignalWire project\n" +
      "  - TO number not reachable, or geo-permissions not enabled\n" +
      "  - Wrong SPACE_URL, PROJECT_ID, or API_TOKEN"
    );
    process.exit(1);
  }
}

main();
