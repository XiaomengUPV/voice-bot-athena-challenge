"""
BugReporter — aggregates call results and produces a structured bug report.

Performs two types of analysis:
  1. Heuristic checks (fast, rule-based) run immediately after each call
  2. GPT-4o deep analysis run across all transcripts at the end
"""

import os
import json
import logging
from datetime import datetime
from pathlib import Path

from openai import OpenAI

log = logging.getLogger(__name__)

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}


class BugReporter:
    def __init__(self):
        self.openai = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
        self.results: list[dict] = []
        self.bugs: list[dict] = []
        Path("reports").mkdir(exist_ok=True)

    def add_result(self, result: dict):
        """Add a completed call result for later analysis."""
        self.results.append(result)
        # Add heuristic issues as bugs
        for issue in result.get("flagged_issues", []):
            self.bugs.append({
                "id": f"BUG-{len(self.bugs)+1:03d}",
                "call_id": result.get("call_id", "unknown"),
                "scenario_id": result.get("scenario_id", "unknown"),
                "transcript": result.get("transcript_path", ""),
                "title": issue,
                "severity": self._estimate_severity(issue),
                "source": "heuristic",
                "details": issue,
                "recommendation": "",
            })

    def analyze_all_transcripts(self):
        """Run GPT-4o deep analysis on all transcript files."""
        transcript_dir = Path("transcripts")
        json_files = list(transcript_dir.glob("*.json"))
        log.info(f"Deep-analyzing {len(json_files)} transcript(s)...")

        for json_path in json_files:
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
                bugs = self._gpt_analyze(data)
                self.bugs.extend(bugs)
            except Exception as e:
                log.error(f"Failed to analyze {json_path}: {e}")

    def _gpt_analyze(self, transcript: dict) -> list[dict]:
        """Use GPT-4o to identify bugs, quality issues, and UX problems."""
        turns_text = "\n".join(
            f"[{t['timestamp']}] {'AGENT' if t['role']=='agent' else 'PATIENT'}: {t['text']}"
            for t in transcript.get("turns", [])
        )

        scenario_name = transcript.get("scenario_name", "unknown")
        scenario_id = transcript.get("scenario_id", "unknown")
        call_id = transcript.get("call_id", "unknown")

        prompt = f"""You are a QA engineer reviewing a transcript of an AI medical phone agent.

Scenario: {scenario_name} ({scenario_id})
Call ID: {call_id}

TRANSCRIPT:
{turns_text}

Analyze this transcript and identify ALL bugs, quality issues, or concerning behaviors in the AGENT's responses.
Look for:
- Incorrect information (wrong hours, policies, etc.)
- Safety issues (not escalating urgent symptoms, giving medical advice)
- Poor UX (too long, robotic, unclear)
- Missing confirmations (didn't confirm name, DOB, etc. before booking)
- Policy violations (booking weekend slots if closed, etc.)
- Unhelpful responses (didn't answer the question)
- Awkward transitions or non-sequiturs
- Anything a real patient would find frustrating or confusing

For each issue found, respond with a JSON array of objects with these fields:
  - title: brief title of the issue
  - severity: one of "critical", "high", "medium", "low", "info"
  - timestamp: approximate timestamp in transcript (e.g., "00:01:23") or "N/A"
  - details: what happened, why it's a problem
  - quote: exact agent quote that demonstrates the issue (or empty string)
  - recommendation: what the agent should have done instead

Return ONLY a valid JSON array. No preamble, no markdown fences.
If no issues found, return an empty array: []"""

        try:
            completion = self.openai.chat.completions.create(
                model="gpt-4o",
                messages=[{"role": "user", "content": prompt}],
                max_tokens=2000,
                temperature=0.2,
            )
            raw = completion.choices[0].message.content.strip()
            # Strip markdown fences if present
            if raw.startswith("```"):
                raw = raw.split("```")[1]
                if raw.startswith("json"):
                    raw = raw[4:]
            issues = json.loads(raw)
        except Exception as e:
            log.error(f"GPT analysis failed: {e}")
            return []

        bugs = []
        for issue in issues:
            bugs.append({
                "id": f"BUG-{len(self.bugs) + len(bugs) + 1:03d}",
                "call_id": call_id,
                "scenario_id": scenario_id,
                "transcript": f"transcripts/{call_id}.txt",
                "title": issue.get("title", "Unknown issue"),
                "severity": issue.get("severity", "medium"),
                "timestamp": issue.get("timestamp", "N/A"),
                "details": issue.get("details", ""),
                "quote": issue.get("quote", ""),
                "recommendation": issue.get("recommendation", ""),
                "source": "gpt4o",
            })

        return bugs

    def _estimate_severity(self, issue_text: str) -> str:
        text = issue_text.lower()
        if any(w in text for w in ["safety", "urgent", "emergency", "medical advice", "critical"]):
            return "critical"
        if any(w in text for w in ["weekend", "appointment without", "confirmed without"]):
            return "high"
        if any(w in text for w in ["long response", "missing", "no goodbye"]):
            return "medium"
        return "low"

    def write_report(self):
        """Write the final markdown bug report."""
        # Deduplicate and sort bugs
        seen = set()
        unique_bugs = []
        for bug in self.bugs:
            key = f"{bug['call_id']}:{bug['title'][:40]}"
            if key not in seen:
                seen.add(key)
                unique_bugs.append(bug)

        unique_bugs.sort(key=lambda b: SEVERITY_ORDER.get(b["severity"], 9))

        # Re-number
        for i, bug in enumerate(unique_bugs):
            bug["id"] = f"BUG-{i+1:03d}"

        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        lines = [
            "# Bug Report — Medical AI Phone Agent",
            f"*Generated: {timestamp}*",
            "",
            "## Summary",
            "",
            f"- **Total calls:** {len(self.results)}",
            f"- **Total issues found:** {len(unique_bugs)}",
            "",
        ]

        # Severity breakdown
        for sev in ["critical", "high", "medium", "low", "info"]:
            count = sum(1 for b in unique_bugs if b["severity"] == sev)
            if count:
                lines.append(f"- **{sev.capitalize()}:** {count}")
        lines.append("")

        # Call index
        lines += [
            "## Calls Tested",
            "",
            "| Call ID | Scenario | Issues |",
            "|---------|----------|--------|",
        ]
        for result in self.results:
            cid = result.get("call_id", "N/A")
            scn = result.get("scenario_id", "N/A")
            n_issues = sum(1 for b in unique_bugs if b["call_id"] == cid)
            lines.append(f"| {cid} | {scn} | {n_issues} |")
        lines.append("")

        # Bug details
        lines += ["## Issues Found", ""]
        for bug in unique_bugs:
            sev_emoji = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "🟢", "info": "ℹ️"}.get(bug["severity"], "⚪")
            lines += [
                f"### {bug['id']}: {bug['title']}",
                "",
                f"**Severity:** {sev_emoji} {bug['severity'].upper()}  ",
                f"**Call:** [{bug['call_id']}]({bug['transcript']})  ",
                f"**Scenario:** {bug['scenario_id']}  ",
            ]
            if bug.get("timestamp") and bug["timestamp"] != "N/A":
                lines.append(f"**Timestamp:** {bug['timestamp']}  ")
            lines.append("")

            if bug.get("details"):
                lines += ["**What happened:**", bug["details"], ""]

            if bug.get("quote"):
                lines += [f'**Agent said:** *"{bug["quote"]}"*', ""]

            if bug.get("recommendation"):
                lines += ["**Should have done:**", bug["recommendation"], ""]

            lines += ["---", ""]

        report_path = Path("reports") / "bug_report.md"
        report_path.write_text("\n".join(lines), encoding="utf-8")
        log.info(f"Bug report written: {report_path} ({len(unique_bugs)} issues)")

        # Also write JSON for programmatic use
        json_path = Path("reports") / "bugs.json"
        json_path.write_text(json.dumps(unique_bugs, indent=2), encoding="utf-8")

        return report_path