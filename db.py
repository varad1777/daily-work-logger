"""Thread-safe SQLite storage for 2-hour work logs and daily AI summary state."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator, List, Optional, Set


@dataclass(frozen=True)
class SlotLog:
    id: int
    work_date: str  # YYYY-MM-DD
    slot_time: str  # e.g., "11:00" or "manual-143210"
    status: str     # "saved" | "skipped"
    note: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class DailySummary:
    work_date: str          # YYYY-MM-DD
    status: str             # "ready" | "completed" | "failed"
    formatted_summary: str
    updated_at: Optional[str]
    error: Optional[str]


class WorkLogDB:
    """Manages local persistence for slot logs and morning copy-ready summaries."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS slot_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    work_date TEXT NOT NULL,
                    slot_time TEXT NOT NULL,
                    status TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(work_date, slot_time)
                );

                CREATE INDEX IF NOT EXISTS idx_slot_logs_date
                    ON slot_logs (work_date, slot_time);

                CREATE TABLE IF NOT EXISTS day_summaries (
                    work_date TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    formatted_summary TEXT NOT NULL DEFAULT '',
                    updated_at TEXT,
                    error TEXT
                );
                """
            )

    @staticmethod
    def _now_iso() -> str:
        return datetime.now().isoformat(timespec="seconds")

    @staticmethod
    def format_sheet_date(iso_date: str) -> str:
        """Convert YYYY-MM-DD to DD/MM/YYYY matching your sheet format."""
        return datetime.strptime(iso_date, "%Y-%m-%d").strftime("%d/%m/%Y")

    def save_slot_log(
        self,
        work_date: str,
        slot_time: str,
        note: str,
        covered_slots: Optional[List[str]] = None,
    ) -> None:
        """Save a note for slot_time and optionally mark earlier missed slots as covered."""
        now = self._now_iso()
        clean_note = note.strip()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO slot_logs (work_date, slot_time, status, note, created_at, updated_at)
                VALUES (?, ?, 'saved', ?, ?, ?)
                ON CONFLICT(work_date, slot_time) DO UPDATE SET
                    status = 'saved',
                    note = excluded.note,
                    updated_at = excluded.updated_at
                """,
                (work_date, slot_time, clean_note, now, now),
            )
            for earlier_slot in covered_slots or []:
                if earlier_slot == slot_time:
                    continue
                conn.execute(
                    """
                    INSERT INTO slot_logs (work_date, slot_time, status, note, created_at, updated_at)
                    VALUES (?, ?, 'skipped', '', ?, ?)
                    ON CONFLICT(work_date, slot_time) DO NOTHING
                    """,
                    (work_date, earlier_slot, now, now),
                )

    def skip_slot_log(
        self,
        work_date: str,
        slot_time: str,
        covered_slots: Optional[List[str]] = None,
    ) -> None:
        """Mark a slot (and optional missed earlier slots) as skipped without overwriting saved notes."""
        now = self._now_iso()
        slots = list(dict.fromkeys([*(covered_slots or []), slot_time]))
        with self._connect() as conn:
            for slot in slots:
                conn.execute(
                    """
                    INSERT INTO slot_logs (work_date, slot_time, status, note, created_at, updated_at)
                    VALUES (?, ?, 'skipped', '', ?, ?)
                    ON CONFLICT(work_date, slot_time) DO NOTHING
                    """,
                    (work_date, slot, now, now),
                )

    def add_manual_log(self, work_date: str, note: str) -> str:
        """Store an ad-hoc note logged manually from the tray or dashboard."""
        now = datetime.now()
        slot_time = f"manual-{now.strftime('%H%M%S')}"
        now_iso = now.isoformat(timespec="seconds")
        with self._connect() as conn:
            suffix = 0
            candidate = slot_time
            while conn.execute(
                "SELECT 1 FROM slot_logs WHERE work_date = ? AND slot_time = ?",
                (work_date, candidate),
            ).fetchone():
                suffix += 1
                candidate = f"{slot_time}-{suffix}"

            conn.execute(
                """
                INSERT INTO slot_logs (work_date, slot_time, status, note, created_at, updated_at)
                VALUES (?, ?, 'saved', ?, ?, ?)
                """,
                (work_date, candidate, note.strip(), now_iso, now_iso),
            )
            return candidate

    def get_saved_logs_for_date(self, work_date: str) -> List[SlotLog]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, work_date, slot_time, status, note, created_at, updated_at
                FROM slot_logs
                WHERE work_date = ? AND status = 'saved' AND TRIM(note) != ''
                ORDER BY created_at ASC, slot_time ASC
                """,
                (work_date,),
            ).fetchall()
        return [SlotLog(**dict(r)) for r in rows]

    def get_all_logs_for_date(self, work_date: str) -> List[SlotLog]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, work_date, slot_time, status, note, created_at, updated_at
                FROM slot_logs
                WHERE work_date = ?
                ORDER BY slot_time ASC, created_at ASC
                """,
                (work_date,),
            ).fetchall()
        return [SlotLog(**dict(r)) for r in rows]

    def get_handled_slots_for_date(self, work_date: str) -> Set[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT slot_time FROM slot_logs WHERE work_date = ?",
                (work_date,),
            ).fetchall()
        return {str(r["slot_time"]) for r in rows}

    def get_past_dates_needing_summary(self, today_iso: str) -> List[str]:
        """Return past working dates with saved notes that do not yet have a ready/completed summary."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT s.work_date
                FROM slot_logs s
                LEFT JOIN day_summaries d ON d.work_date = s.work_date
                WHERE s.work_date < ?
                  AND s.status = 'saved'
                  AND TRIM(s.note) != ''
                  AND (d.status IS NULL OR d.status = 'failed')
                ORDER BY s.work_date ASC
                """,
                (today_iso,),
            ).fetchall()
        return [str(r["work_date"]) for r in rows]

    def get_ready_past_summaries(self, today_iso: str) -> List[DailySummary]:
        """Return past dates whose AI summary is ready to be shown in the morning copy popup."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT work_date, status, formatted_summary, updated_at, error
                FROM day_summaries
                WHERE work_date < ? AND status = 'ready' AND TRIM(formatted_summary) != ''
                ORDER BY work_date DESC
                """,
                (today_iso,),
            ).fetchall()
        return [DailySummary(**dict(r)) for r in rows]

    def get_summary_record(self, work_date: str) -> Optional[DailySummary]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT work_date, status, formatted_summary, updated_at, error
                FROM day_summaries
                WHERE work_date = ?
                """,
                (work_date,),
            ).fetchone()
        return DailySummary(**dict(row)) if row else None

    def save_ready_summary(self, work_date: str, formatted_summary: str) -> None:
        now = self._now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO day_summaries (work_date, status, formatted_summary, updated_at, error)
                VALUES (?, 'ready', ?, ?, NULL)
                ON CONFLICT(work_date) DO UPDATE SET
                    status = 'ready',
                    formatted_summary = excluded.formatted_summary,
                    updated_at = excluded.updated_at,
                    error = NULL
                """,
                (work_date, formatted_summary, now),
            )

    def mark_summary_completed(self, work_date: str, final_summary: Optional[str] = None) -> None:
        now = self._now_iso()
        with self._connect() as conn:
            if final_summary is not None:
                conn.execute(
                    """
                    INSERT INTO day_summaries (work_date, status, formatted_summary, updated_at, error)
                    VALUES (?, 'completed', ?, ?, NULL)
                    ON CONFLICT(work_date) DO UPDATE SET
                        status = 'completed',
                        formatted_summary = excluded.formatted_summary,
                        updated_at = excluded.updated_at,
                        error = NULL
                    """,
                    (work_date, final_summary.strip(), now),
                )
            else:
                conn.execute(
                    """
                    UPDATE day_summaries
                    SET status = 'completed', updated_at = ?, error = NULL
                    WHERE work_date = ?
                    """,
                    (now, work_date),
                )

    def mark_summary_failed(self, work_date: str, error: str) -> None:
        now = self._now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO day_summaries (work_date, status, formatted_summary, updated_at, error)
                VALUES (?, 'failed', '', ?, ?)
                ON CONFLICT(work_date) DO UPDATE SET
                    status = 'failed',
                    updated_at = excluded.updated_at,
                    error = excluded.error
                """,
                (work_date, now, error[:500]),
            )

    def get_recent_summaries(self, limit: int = 10) -> List[DailySummary]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT work_date, status, formatted_summary, updated_at, error
                FROM day_summaries
                ORDER BY work_date DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [DailySummary(**dict(r)) for r in rows]
