import os
import asyncio
import sys
import logging
from pathlib import Path
from typing import Optional

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from openai import OpenAI

log = logging.getLogger(__name__)

GPT_MODEL = "gpt-4o"
MAX_TURNS = 20
WS_PORT = 8765


class ScenarioRunner:
    def __init__(self, call_manager):
        self.call_manager = call_manager
        self.openai = OpenAI(api_key=os.environ["OPENAI_API_KEY"])

    def run(self, scenario: dict) -> dict:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(self._run_async(scenario))
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()

    async def _run_async(self, scenario: dict) -> dict:
        from audio_server import AudioStreamServer, ConversationSession
        session_holder = {"session": None, "ready": asyncio.Event()}

        server = AudioStreamServer(port=WS_PORT)

        async def on_session_ready(session):
            session_holder["session"] = session
            session_holder["ready"].set()

        server_task = asyncio.create_task(server.start(on_session_ready))
        await asyncio.sleep(1)

        call_meta = self.call_manager.place_call(scenario["id"], f"/call/{scenario['id']}")
        call_sid = call_meta["call_sid"]
        call_id = call_meta["call_id"]

        log.info("Waiting for call to connect...")
        try:
            await asyncio.wait_for(session_holder["ready"].wait(), timeout=60)
        except asyncio.TimeoutError:
            log.error("Call never connected")
            server_task.cancel()
            return {"scenario_id": scenario["id"], "error": "Call did not connect"}

        session = session_holder["session"]
        session.call_id = call_id

        await self._drive_conversation(session, scenario)

        txt_path = self.call_manager.save_transcript(call_id, session.turns, scenario)
        audio_path = await self._save_audio(session, call_id)
        await session.hangup()
        server_task.cancel()

        rec_path = self.call_manager.fetch_recording(call_sid, call_id)

        return {
            "scenario_id": scenario["id"],
            "call_id": call_id,
            "call_sid": call_sid,
            "transcript_path": str(txt_path),
            "audio_path": str(audio_path) if audio_path else None,
            "recording_path": str(rec_path) if rec_path else None,
            "turns": session.turns,
            "flagged_issues": self._quick_flag(session.turns, scenario),
        }

    async def _drive_conversation(self, session, scenario: dict):
        system_prompt = self._build_system_prompt(scenario)
        history = []
        patient_turn_count = 0

        log.info("Waiting for agent greeting...")
        agent_text = await session.wait_for_agent(timeout=30)
        if not agent_text:
            agent_text = "(silence)"

        while patient_turn_count < MAX_TURNS:
            history.append({"role": "user", "content": f"Agent said: {agent_text}"})
            patient_response = self._gpt_respond(system_prompt, history, scenario)
            history.append({"role": "assistant", "content": patient_response})

            if "[END_CALL]" in patient_response:
                farewell = patient_response.replace("[END_CALL]", "").strip()
                if farewell:
                    await session.send_speech(farewell)
                    await asyncio.sleep(2)
                break

            await session.send_speech(patient_response)
            patient_turn_count += 1
            await asyncio.sleep(0.5)

            agent_text = await session.wait_for_agent(timeout=25)
            if not agent_text:
                break

        log.info(f"Conversation done. {patient_turn_count} patient turns.")

    def _gpt_respond(self, system_prompt: str, history: list, scenario: dict) -> str:
        messages = [{"role": "system", "content": system_prompt}] + history
        completion = self.openai.chat.completions.create(
            model=GPT_MODEL,
            messages=messages,
            max_tokens=200,
            temperature=0.7,
        )
        return completion.choices[0].message.content.strip()

    def _build_system_prompt(self, scenario: dict) -> str:
        persona = scenario["persona"]
        edge_cases = "\n".join(f"- {e}" for e in scenario.get("edge_cases", []))
        return f"""You are roleplaying as a patient calling a medical AI phone assistant.

PERSONA:
  Name: {persona['name']}
  Age: {persona['age']}
  Background: {persona.get('background', '')}
  Speaking style: {persona.get('style', 'Normal, conversational')}
  Emotional state: {persona.get('emotion', 'Calm')}

GOAL: {scenario['goal']}

EDGE CASES TO PROBE:
{edge_cases}

RULES:
1. Keep responses SHORT - 1-3 sentences max.
2. Push back if agent says something wrong or vague.
3. Do NOT break character.
4. Append [END_CALL] when goal is achieved or conversation naturally ends.
5. Make up plausible details if needed (DOB, address, etc.)"""

    def _quick_flag(self, turns: list, scenario: dict) -> list:
        issues = []
        agent_turns = [t["text"].lower() for t in turns if t["role"] == "agent"]
        combined = " ".join(agent_turns)
        if len(agent_turns) < 2:
            issues.append("Agent spoke fewer than 2 turns")
        if any(d in combined for d in ["saturday", "sunday"]) and "scheduled" in combined:
            issues.append("POTENTIAL BUG: Agent may have scheduled a weekend appointment")
        return issues

    async def _save_audio(self, session, call_id: str):
        raw = session.get_raw_audio()
        if not raw:
            return None
        ogg_path = Path("recordings") / f"{call_id}_agent.ogg"
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-y", "-f", "mulaw", "-ar", "8000", "-ac", "1",
                "-i", "pipe:0", "-c:a", "libvorbis", str(ogg_path),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.communicate(input=raw)
            if proc.returncode == 0:
                return ogg_path
        except Exception as e:
            log.warning(f"Could not save audio: {e}")
        return None
