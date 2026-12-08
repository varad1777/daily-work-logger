"""Background scheduler for 2-hour check-in popups and morning previous-day copy popups."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Sequence, Set

from config import Settings
from db import DailySummary, WorkLogDB
from sync_service import SummaryOutcome, generate_summary_for_date

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DueSlot:
    work_date: str            # YYYY-MM-DD
    slot_time: str            # Latest due unhandled slot, e.g. "13:00"
    covered_slots: List[str]  # Earlier unhandled slots covered by this catch-up popup
    window_label: str         # Human-readable range, e.g. "09:00 – 13:00"


def _parse_today_dt(date_obj, hhmm: str) -> datetime:
    hour_str, min_str = hhmm.split(":", 1)
    return datetime(date_obj.year, date_obj.month, date_obj.day, int(hour_str), int(min_str))


def _slot_start_label(slots: Sequence[str], target_slot: str, work_start_time: str) -> str:
    if target_slot not in slots:
        return work_start_time
    idx = list(slots).index(target_slot)
    return work_start_time if idx == 0 else slots[idx - 1]


def evaluate_due_slot(
    *,
    now: datetime,
    slots: Sequence[str],
    work_days: Sequence[int],
    work_start_time: str,
    handled_slots: Set[str],
    snooze_until: Dict[str, datetime],
) -> Optional[DueSlot]:
    """Return the latest unhandled slot that is due and not currently snoozed."""
    if now.weekday() not in work_days:
        return None

    ordered_slots = sorted(slots)
    due_unhandled: List[str] = []
    for slot in ordered_slots:
        if slot in handled_slots:
            continue
        slot_dt = _parse_today_dt(now.date(), slot)
        if now >= slot_dt:
            due_unhandled.append(slot)

    if not due_unhandled:
        return None

    latest_slot = due_unhandled[-1]
    snoozed_dt = snooze_until.get(latest_slot)
    if snoozed_dt is not None and now < snoozed_dt:
        return None

    covered = due_unhandled[:-1]
    first_slot = due_unhandled[0]
    start_label = _slot_start_label(ordered_slots, first_slot, work_start_time)
    return DueSlot(
        work_date=now.strftime("%Y-%m-%d"),
        slot_time=latest_slot,
        covered_slots=covered,
        window_label=f"{start_label} – {latest_slot}",
    )


class WorkScheduler:
    """Runs periodic checks for morning copy popups and 2-hour check-ins."""

    def __init__(
        self,
        *,
        settings_provider: Callable[[], Settings],
        db: WorkLogDB,
        on_due_popup: Callable[[DueSlot], None],
        on_due_morning_copy: Callable[[DailySummary], None],
        on_summary_error: Optional[Callable[[SummaryOutcome], None]] = None,
    ) -> None:
        self._settings_provider = settings_provider
        self._db = db
        self._on_due_popup = on_due_popup
        self._on_due_morning_copy = on_due_morning_copy
        self._on_summary_error = on_summary_error

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._popup_open = False
        self._snooze_date: Optional[str] = None
        self._snooze_until: Dict[str, datetime] = {}
        self._morning_snooze_until: Dict[str, datetime] = {}
        self._last_summary_attempt: Dict[str, float] = {}

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run_loop, name="WorkScheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()

    def wake_now(self) -> None:
        self._wake_event.set()

    def set_popup_open(self, is_open: bool) -> None:
        with self._lock:
            self._popup_open = is_open

    def snooze_slot(self, slot_time: str, minutes: int) -> datetime:
        target = datetime.now() + timedelta(minutes=minutes)
        with self._lock:
            today_iso = datetime.now().strftime("%Y-%m-%d")
            if self._snooze_date != today_iso:
                self._snooze_until.clear()
                self._snooze_date = today_iso
            self._snooze_until[slot_time] = target
            self._popup_open = False
        logger.info("Snoozed slot %s for %d min (until %s)", slot_time, minutes, target.strftime("%H:%M:%S"))
        return target

    def clear_snooze(self, slot_time: str) -> None:
        with self._lock:
            self._snooze_until.pop(slot_time, None)
            self._popup_open = False

    def snooze_morning_copy(self, work_date: str, minutes: int) -> datetime:
        target = datetime.now() + timedelta(minutes=minutes)
        with self._lock:
            self._morning_snooze_until[work_date] = target
            self._popup_open = False
        logger.info("Snoozed morning copy popup for %s (%d min)", work_date, minutes)
        return target

    def clear_morning_snooze(self, work_date: str) -> None:
        with self._lock:
            self._morning_snooze_until.pop(work_date, None)
            self._popup_open = False

    def _run_loop(self) -> None:
        self._wake_event.wait(timeout=2.0)

        while not self._stop_event.is_set():
            settings = self._settings_provider()
            try:
                self._tick(settings)
            except Exception:
                logger.exception("Error inside scheduler tick")

            self._wake_event.clear()
            self._wake_event.wait(timeout=settings.check_interval_seconds)

    def _tick(self, settings: Settings) -> None:
        now = datetime.now()
        today_iso = now.strftime("%Y-%m-%d")

        with self._lock:
            if self._snooze_date != today_iso:
                self._snooze_until.clear()
                self._snooze_date = today_iso

        # 1. On working days, prepare AI summaries for previous working day(s) and pop up to copy.
        if now.weekday() in settings.work_days:
            self._prepare_missing_past_summaries(settings, today_iso)
            due_summary = self._find_due_morning_summary(now, today_iso)
            if due_summary is not None:
                with self._lock:
                    if self._popup_open:
                        return
                    self._popup_open = True
                self._on_due_morning_copy(due_summary)
                return

        # 2. Check if a 2-hour check-in popup is due.
        with self._lock:
            if self._popup_open:
                return
            snooze_snapshot = dict(self._snooze_until)

        handled = self._db.get_handled_slots_for_date(today_iso)
        due = evaluate_due_slot(
            now=now,
            slots=settings.popup_slots,
            work_days=settings.work_days,
            work_start_time=settings.work_start_time,
            handled_slots=handled,
            snooze_until=snooze_snapshot,
        )
        if due is not None:
            with self._lock:
                if self._popup_open:
                    return
                self._popup_open = True
            self._on_due_popup(due)

    def _prepare_missing_past_summaries(self, settings: Settings, today_iso: str) -> None:
        pending = self._db.get_past_dates_needing_summary(today_iso)
        if not pending:
            return

        now_mono = time.monotonic()
        for work_date in pending:
            last_try = self._last_summary_attempt.get(work_date, -1e9)
            if (now_mono - last_try) < settings.summary_retry_seconds:
                continue
            self._last_summary_attempt[work_date] = now_mono
            outcome = generate_summary_for_date(settings, self._db, work_date)
            if not outcome.success and self._on_summary_error is not None:
                self._on_summary_error(outcome)

    def _find_due_morning_summary(self, now: datetime, today_iso: str) -> Optional[DailySummary]:
        with self._lock:
            if self._popup_open:
                return None
            morning_snoozes = dict(self._morning_snooze_until)

        ready_list = self._db.get_ready_past_summaries(today_iso)
        for item in ready_list:
            snoozed_dt = morning_snoozes.get(item.work_date)
            if snoozed_dt is not None and now < snoozed_dt:
                continue
            return item
        return None
