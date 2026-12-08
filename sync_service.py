"""Generates and caches AI-formatted daily summaries in SQLite using OpenRouter."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import List

from ai_summarizer import AISummarizerError, summarize_day_logs
from config import Settings
from db import WorkLogDB

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SummaryOutcome:
    work_date: str
    sheet_date: str
    success: bool
    message: str
    summary_text: str = ""


def generate_summary_for_date(settings: Settings, db: WorkLogDB, work_date: str) -> SummaryOutcome:
    """Summarize all saved logs for work_date via OpenRouter and store as ready."""
    sheet_date = db.format_sheet_date(work_date)
    logs = db.get_saved_logs_for_date(work_date)
    if not logs:
        return SummaryOutcome(
            work_date=work_date,
            sheet_date=sheet_date,
            success=False,
            message=f"No saved notes found for {sheet_date}.",
        )

    missing = settings.missing_credentials()
    if missing:
        err = "Missing configuration: " + ", ".join(missing)
        db.mark_summary_failed(work_date, err)
        return SummaryOutcome(
            work_date=work_date,
            sheet_date=sheet_date,
            success=False,
            message=err,
        )

    try:
        summary = summarize_day_logs(
            api_key=settings.openrouter_api_key,
            model=settings.openrouter_model,
            sheet_date=sheet_date,
            logs=logs,
        )
        db.save_ready_summary(work_date, summary)
        msg = f"Summary ready for {sheet_date}."
        logger.info(msg)
        return SummaryOutcome(
            work_date=work_date,
            sheet_date=sheet_date,
            success=True,
            message=msg,
            summary_text=summary,
        )
    except AISummarizerError as exc:
        err = str(exc)
        logger.warning("OpenRouter summary failed for %s: %s", sheet_date, err)
        db.mark_summary_failed(work_date, err)
        return SummaryOutcome(
            work_date=work_date,
            sheet_date=sheet_date,
            success=False,
            message=err,
        )
    except Exception as exc:  # pragma: no cover - defensive guard for background thread
        err = f"Unexpected error generating summary: {exc}"
        logger.exception("Unexpected error summarizing %s", sheet_date)
        db.mark_summary_failed(work_date, err)
        return SummaryOutcome(
            work_date=work_date,
            sheet_date=sheet_date,
            success=False,
            message=err,
        )


def prepare_pending_past_summaries(settings: Settings, db: WorkLogDB, today_iso: str) -> List[SummaryOutcome]:
    """Generate summaries for all past working days that don't have one ready yet."""
    pending_dates = db.get_past_dates_needing_summary(today_iso)
    return [generate_summary_for_date(settings, db, d) for d in pending_dates]
