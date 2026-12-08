"""Unit tests for DB, scheduler, AI summarizer, morning copy flow, and UI instantiation."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ai_summarizer import AISummarizerError, clean_bullet_summary, summarize_day_logs
from app import send_open_dashboard_signal
from config import Settings
from db import DailySummary, SlotLog, WorkLogDB
from popup_ui import CheckInPopup, DashboardWindow, MorningCopyPopup, open_url_in_chrome
from scheduler import DueSlot, WorkScheduler, evaluate_due_slot
from sync_service import prepare_pending_past_summaries


class TestWorkLogDB(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = WorkLogDB(Path(self.tmp.name) / "test.db")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_save_covered_slots_and_friday_to_monday_summary_lifecycle(self) -> None:
        # Friday logs (2026-12-04)
        self.db.save_slot_log("2026-12-04", "13:00", "debugged auth flow", covered_slots=["11:00"])
        self.db.save_slot_log("2026-12-04", "15:00", "reviewed PRs")
        self.db.add_manual_log("2026-12-04", "deployed hotfix")

        handled = self.db.get_handled_slots_for_date("2026-12-04")
        self.assertTrue({"11:00", "13:00", "15:00"}.issubset(handled))
        self.assertTrue(any(s.startswith("manual-") for s in handled))

        saved = self.db.get_saved_logs_for_date("2026-12-04")
        self.assertEqual(len(saved), 3)

        # On Monday morning (2026-12-07), Friday needs AI summary.
        self.assertEqual(self.db.get_past_dates_needing_summary("2026-12-07"), ["2026-12-04"])

        # After AI generates summary, Friday moves to ready-for-popup queue.
        self.db.save_ready_summary("2026-12-04", "- debugged auth flow\n- reviewed PRs")
        self.assertEqual(self.db.get_past_dates_needing_summary("2026-12-07"), [])
        ready = self.db.get_ready_past_summaries("2026-12-07")
        self.assertEqual(len(ready), 1)
        self.assertEqual(ready[0].work_date, "2026-12-04")

        # After user copies & clicks Mark as Done, Friday is completed and won't pop up again.
        self.db.mark_summary_completed("2026-12-04", "- debugged auth flow\n- reviewed PRs")
        self.assertEqual(self.db.get_ready_past_summaries("2026-12-07"), [])
        self.assertEqual(self.db.get_past_dates_needing_summary("2026-12-07"), [])


class TestAISummarizer(unittest.TestCase):
    def test_clean_bullet_summary_strips_think_and_normalizes_bullets(self) -> None:
        raw = """<think>Let me organize the user's tasks cleanly.</think>
Here are your tasks:
* understand the **cpt** and sft
1. meeting with team for API architecture
• solved 1 leetcode question"""
        cleaned = clean_bullet_summary(raw)
        self.assertEqual(
            cleaned,
            "- understand the cpt and sft\n- meeting with team for API architecture\n- solved 1 leetcode question",
        )

    @patch("ai_summarizer.requests.post")
    def test_summarize_day_logs_calls_openrouter_and_retries(self, mock_post: MagicMock) -> None:
        fail_resp = MagicMock(status_code=503, text="busy")
        ok_resp = MagicMock(
            status_code=200,
            json=lambda: {
                "choices": [{"message": {"content": "- built daily logger\n- edited morning popup"}}]
            },
        )
        mock_post.side_effect = [fail_resp, ok_resp]

        logs = [
            SlotLog(1, "2026-12-03", "11:00", "saved", "built daily logger", "2026-12-03T11:00:00", "2026-12-03T11:00:00")
        ]
        with patch("ai_summarizer.time.sleep"):
            result = summarize_day_logs(
                api_key="test-key",
                model="openrouter/free",
                sheet_date="03/12/2026",
                logs=logs,
            )
        self.assertEqual(result, "- built daily logger\n- edited morning popup")

    def test_missing_key_raises(self) -> None:
        logs = [
            SlotLog(1, "2026-12-03", "11:00", "saved", "task", "2026-12-03T11:00:00", "2026-12-03T11:00:00")
        ]
        with self.assertRaises(AISummarizerError):
            summarize_day_logs(api_key="", model="openrouter/free", sheet_date="03/12/2026", logs=logs)


class TestScheduler(unittest.TestCase):
    SLOTS = ["11:00", "13:00", "15:00", "17:00", "18:00"]
    WORK_DAYS = [0, 1, 2, 3, 4]

    def test_no_popups_on_saturday_and_sunday(self) -> None:
        sat = datetime(2026, 12, 5, 11, 30)  # Saturday
        sun = datetime(2026, 12, 6, 15, 0)   # Sunday
        self.assertIsNone(
            evaluate_due_slot(
                now=sat,
                slots=self.SLOTS,
                work_days=self.WORK_DAYS,
                work_start_time="09:00",
                handled_slots=set(),
                snooze_until={},
            )
        )
        self.assertIsNone(
            evaluate_due_slot(
                now=sun,
                slots=self.SLOTS,
                work_days=self.WORK_DAYS,
                work_start_time="09:00",
                handled_slots=set(),
                snooze_until={},
            )
        )

    def test_snooze_and_catchup_after_sleep(self) -> None:
        now = datetime(2026, 12, 3, 15, 10)  # Thursday
        due = evaluate_due_slot(
            now=now,
            slots=self.SLOTS,
            work_days=self.WORK_DAYS,
            work_start_time="09:00",
            handled_slots={"11:00"},
            snooze_until={},
        )
        self.assertIsNotNone(due)
        assert due is not None
        self.assertEqual(due.slot_time, "15:00")
        self.assertEqual(due.covered_slots, ["13:00"])
        self.assertEqual(due.window_label, "11:00 – 15:00")

        snooze = {"15:00": now + timedelta(minutes=10)}
        self.assertIsNone(
            evaluate_due_slot(
                now=datetime(2026, 12, 3, 15, 15),
                slots=self.SLOTS,
                work_days=self.WORK_DAYS,
                work_start_time="09:00",
                handled_slots={"11:00"},
                snooze_until=snooze,
            )
        )
        due_after = evaluate_due_slot(
            now=datetime(2026, 12, 3, 15, 20),
            slots=self.SLOTS,
            work_days=self.WORK_DAYS,
            work_start_time="09:00",
            handled_slots={"11:00"},
            snooze_until=snooze,
        )
        self.assertIsNotNone(due_after)


class TestEndToEndMorningFlow(unittest.TestCase):
    @patch("sync_service.summarize_day_logs")
    def test_monday_morning_prepares_friday_popup_and_respects_snooze(self, mock_ai: MagicMock) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            settings = Settings(
                app_dir=tmp_path,
                openrouter_api_key="sk-or-test",
                openrouter_model="openrouter/free",
                google_sheet_url="https://docs.google.com/spreadsheets/d/abc/edit",
                work_start_time="09:00",
                popup_slots=["11:00", "13:00", "15:00", "17:00", "18:00"],
                work_days=[0, 1, 2, 3, 4],
                db_path=tmp_path / "worklog.db",
                log_path=tmp_path / "app.log",
            )
            db = WorkLogDB(settings.db_path)
            db.save_slot_log("2026-12-04", "11:00", "worked on auth service")
            db.save_slot_log("2026-12-04", "17:00", "KT to team")
            mock_ai.return_value = "- worked on auth service\n- KT to team"

            outcomes = prepare_pending_past_summaries(settings, db, today_iso="2026-12-07")
            self.assertEqual(len(outcomes), 1)
            self.assertTrue(outcomes[0].success)

            ready = db.get_ready_past_summaries("2026-12-07")
            self.assertEqual(len(ready), 1)
            self.assertEqual(ready[0].formatted_summary, "- worked on auth service\n- KT to team")

            scheduler = WorkScheduler(
                settings_provider=lambda: settings,
                db=db,
                on_due_popup=lambda _d: None,
                on_due_morning_copy=lambda _s: None,
            )
            scheduler.snooze_morning_copy("2026-12-04", 10)
            self.assertIsNone(scheduler._find_due_morning_summary(datetime.now(), "2026-12-07"))

            scheduler.clear_morning_snooze("2026-12-04")
            due = scheduler._find_due_morning_summary(datetime.now(), "2026-12-07")
            self.assertIsNotNone(due)
            assert due is not None
            self.assertEqual(due.work_date, "2026-12-04")


class TestUIInstantiation(unittest.TestCase):
    def test_all_windows_instantiate_cleanly(self) -> None:
        import customtkinter as ctk

        with tempfile.TemporaryDirectory() as tmpdir:
            db = WorkLogDB(Path(tmpdir) / "ui.db")
            root = ctk.CTk()
            root.withdraw()
            try:
                due = DueSlot(
                    work_date="2026-12-03",
                    slot_time="11:00",
                    covered_slots=[],
                    window_label="09:00 – 11:00",
                )
                popup = CheckInPopup(
                    root,
                    due=due,
                    existing_notes_count=0,
                    on_save=lambda _d, _n: None,
                    on_snooze=lambda _d, _m: None,
                    on_skip=lambda _d: None,
                )
                morning = MorningCopyPopup(
                    root,
                    summary=DailySummary(
                        work_date="2026-12-02",
                        status="ready",
                        formatted_summary="- tested UI",
                        updated_at=None,
                        error=None,
                    ),
                    sheet_url="https://docs.google.com/spreadsheets/d/abc/edit",
                    on_mark_done=lambda _wd, _txt: None,
                    on_snooze=lambda _wd, _m: None,
                    on_regenerate=lambda _wd, _cb: None,
                )
                dash = DashboardWindow(
                    root,
                    db=db,
                    sheet_url="https://docs.google.com/spreadsheets/d/abc/edit",
                    missing_config=[],
                    on_add_manual_note=lambda _t: None,
                    on_prepare_pending=lambda: None,
                    on_summarize_today=lambda: None,
                    on_test_popup=lambda: None,
                )
                popup.update()
                morning.update()
                dash.update()
                popup.destroy()
                morning.destroy()
                dash.destroy()
            finally:
                root.destroy()


class TestSingleInstanceIPC(unittest.TestCase):
    def test_send_open_dashboard_signal(self) -> None:
        import socket

        with tempfile.TemporaryDirectory() as tmpdir:
            port_file = Path(tmpdir) / "ipc.port"
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
                srv.bind(("127.0.0.1", 0))
                srv.listen(1)
                port_file.write_text(str(srv.getsockname()[1]), encoding="utf-8")
                self.assertTrue(send_open_dashboard_signal(port_file))
                conn, _ = srv.accept()
                with conn:
                    self.assertEqual(conn.recv(64), b"OPEN_DASHBOARD\n")


class TestChromeLauncher(unittest.TestCase):
    @patch("popup_ui.subprocess.Popen")
    @patch("popup_ui.find_chrome_executable", return_value=Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"))
    def test_opens_sheet_url_in_chrome_when_present(self, _mock_find: MagicMock, mock_popen: MagicMock) -> None:
        url = "https://docs.google.com/spreadsheets/d/abc/edit"
        self.assertTrue(open_url_in_chrome(url))
        mock_popen.assert_called_once_with([r"C:\Program Files\Google\Chrome\Application\chrome.exe", url])

    @patch("popup_ui.webbrowser.open")
    @patch("popup_ui.find_chrome_executable", return_value=None)
    def test_falls_back_to_default_browser_when_chrome_missing(self, _mock_find: MagicMock, mock_wb: MagicMock) -> None:
        url = "https://docs.google.com/spreadsheets/d/abc/edit"
        self.assertFalse(open_url_in_chrome(url))
        mock_wb.assert_called_once_with(url)


if __name__ == "__main__":
    unittest.main()
