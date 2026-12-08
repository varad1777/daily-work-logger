"""OpenRouter AI summarizer using openrouter/free to format daily bullet points."""

from __future__ import annotations

import re
import time
from typing import Sequence

import requests

from db import SlotLog

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


class AISummarizerError(Exception):
    """Raised when OpenRouter summarization fails or produces unusable output."""


SYSTEM_PROMPT = """You summarize a software engineer's raw 2-hour work check-ins into clean daily task bullet points for a company tracking Google Sheet.

Style rules (follow strictly):
1. Output ONLY bullet points, one per line, each starting with "- " (hyphen + space).
2. Keep each bullet concise, clear, and technical — matching this style:
   - studied LoRA and QLoRA fine-tuning workflows
   - reviewed pull requests for auth token refresh
   - sync meeting with team on API architecture and next steps
   - knowledge transfer session on project folder structure and setup
3. Merge overlapping or repeated notes from different hours into single clean bullets.
4. Fix typos/grammar lightly, but NEVER invent tasks, meetings, or details not in the raw notes.
5. Do NOT include any intro text, outro text, dates, headings, numbering, bold formatting, or code fences."""


def _format_raw_logs_prompt(sheet_date: str, logs: Sequence[SlotLog]) -> str:
    lines = [f"Date: {sheet_date}", "Raw work logs across the day:"]
    for log in logs:
        label = log.slot_time
        if label.startswith("manual-"):
            label = f"Note ({log.created_at[11:16]})"
        lines.append(f"[{label}] {log.note.strip()}")
    lines.append("\nWrite the final clean bullet list:")
    return "\n".join(lines)


def clean_bullet_summary(raw_text: str) -> str:
    """Normalize LLM response into clean '- ...' lines without thinking tags or chatter."""
    # Strip <think>...</think> reasoning blocks emitted by some free reasoning models.
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL | re.IGNORECASE).strip()
    # Strip markdown code fences if present.
    cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    bullets = []
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        lower = line.lower()
        if lower.startswith(("here are", "here is", "summary:", "tasks:", "daily update:")):
            continue
        # Normalize bullet prefixes (-, *, •, numbered lists like "1.")
        line = re.sub(r"^(?:[-*•]+|\d+[.)])\s*", "", line).strip()
        # Remove wrapping bold markers
        line = line.replace("**", "").strip()
        if line:
            bullets.append(f"- {line}")

    return "\n".join(bullets)


def summarize_day_logs(
    *,
    api_key: str,
    model: str,
    sheet_date: str,
    logs: Sequence[SlotLog],
    max_attempts: int = 3,
    timeout_seconds: int = 45,
) -> str:
    """Summarize raw logs via OpenRouter and return formatted '- ...' bullet text."""
    if not logs:
        raise AISummarizerError("No logs provided to summarize.")
    if not api_key:
        raise AISummarizerError("OPENROUTER_API_KEY is missing.")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://localhost/daily-work-logger",
        "X-Title": "Daily Work Logger",
    }
    payload = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": _format_raw_logs_prompt(sheet_date, logs)},
        ],
    }

    last_error = "Unknown OpenRouter error"
    for attempt in range(1, max_attempts + 1):
        try:
            resp = requests.post(
                OPENROUTER_URL,
                headers=headers,
                json=payload,
                timeout=timeout_seconds,
            )
            if resp.status_code >= 400:
                last_error = f"HTTP {resp.status_code}: {resp.text[:250]}"
            else:
                data = resp.json()
                choices = data.get("choices") or []
                if choices:
                    content = (choices[0].get("message") or {}).get("content") or ""
                    summary = clean_bullet_summary(content)
                    if summary:
                        return summary
                    last_error = "OpenRouter returned empty bullet summary."
                else:
                    last_error = f"Unexpected OpenRouter response: {str(data)[:250]}"
        except requests.RequestException as exc:
            last_error = f"Network error calling OpenRouter: {exc}"
        except ValueError as exc:
            last_error = f"Invalid JSON from OpenRouter: {exc}"

        if attempt < max_attempts:
            time.sleep(2 * attempt)

    raise AISummarizerError(last_error)
