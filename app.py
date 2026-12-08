"""Main desktop application: Windows system tray icon, check-in popups, and morning copy popup."""

from __future__ import annotations

import argparse
import ctypes
import logging
import queue
import socket
import sys
import threading
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable, Optional, Tuple

import customtkinter as ctk
from PIL import Image, ImageDraw
import pystray

from ai_summarizer import summarize_day_logs
from config import APP_DIR, Settings, load_settings
from db import DailySummary, WorkLogDB
from popup_ui import CheckInPopup, DashboardWindow, MorningCopyPopup
from scheduler import DueSlot, WorkScheduler
from sync_service import SummaryOutcome, generate_summary_for_date, prepare_pending_past_summaries

logger = logging.getLogger("daily_work_logger")


def setup_logging(log_path) -> None:
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    file_handler = RotatingFileHandler(
        log_path, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)

    if sys.stdout is not None:
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(formatter)
        root_logger.addHandler(stream_handler)


def acquire_single_instance_lock():
    """Ensure only one instance runs per Windows user session."""
    if sys.platform != "win32":
        return object()
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\DailyWorkLoggerMutex")
    last_err = ctypes.windll.kernel32.GetLastError()
    if last_err == 183:  # ERROR_ALREADY_EXISTS
        return None
    return mutex


def create_tray_image() -> Image.Image:
    """Generate a clean 64x64 tray icon image in memory."""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(31, 83, 141, 255))
    draw.rounded_rectangle((10, 10, 54, 54), radius=10, outline=(147, 197, 253, 255), width=2)
    draw.line((17, 22, 24, 44, 32, 28, 40, 44, 47, 22), fill=(255, 255, 255, 255), width=4, joint="curve")
    return img


def send_open_dashboard_signal(port_file: Path) -> bool:
    """Ask an already-running instance to bring up the dashboard window."""
    if not port_file.exists():
        return False
    try:
        port = int(port_file.read_text(encoding="utf-8").strip())
        with socket.create_connection(("127.0.0.1", port), timeout=1.5) as sock:
            sock.sendall(b"OPEN_DASHBOARD\n")
        return True
    except (OSError, ValueError):
        return False


class DailyWorkLoggerApp:
    """Coordinates Tkinter mainloop, pystray menu, SQLite DB, and WorkScheduler."""

    def __init__(
        self,
        *,
        show_test_popup: bool = False,
        show_test_morning: bool = False,
        show_dashboard: bool = False,
    ) -> None:
        self.settings: Settings = load_settings()
        self.db = WorkLogDB(self.settings.db_path)
        self.ui_queue: queue.Queue[Tuple[str, Any]] = queue.Queue()

        self._paused_date: Optional[str] = None
        self._dashboard: Optional[DashboardWindow] = None
        self._active_popup: Optional[ctk.CTkToplevel] = None
        self._tray: Optional[pystray.Icon] = None
        self._ipc_socket: Optional[socket.socket] = None
        self._ipc_port_file = self.settings.app_dir / "data" / "ipc.port"

        self.root = ctk.CTk()
        self.root.withdraw()

        self.scheduler = WorkScheduler(
            settings_provider=self._get_settings,
            db=self.db,
            on_due_popup=lambda due: self.ui_queue.put(("due_popup", due)),
            on_due_morning_copy=lambda summary: self.ui_queue.put(("morning_copy_popup", summary)),
            on_summary_error=self._handle_summary_error,
        )

        if show_dashboard:
            self.root.after(300, lambda: self.ui_queue.put(("open_dashboard", None)))
        if show_test_popup:
            self.root.after(400, lambda: self.ui_queue.put(("manual_popup", None)))
        elif show_test_morning:
            self.root.after(400, lambda: self.ui_queue.put(("test_morning_popup", None)))

    def _get_settings(self) -> Settings:
        self.settings = load_settings()
        return self.settings

    def _is_paused_today(self) -> bool:
        return self._paused_date == datetime.now().strftime("%Y-%m-%d")

    def _toggle_pause_today(self, _icon=None, _item=None) -> None:
        today = datetime.now().strftime("%Y-%m-%d")
        if self._paused_date == today:
            self._paused_date = None
            self._notify("Work Logger Resumed", "2-hour reminders resumed for today.")
        else:
            self._paused_date = today
            self._notify("Work Logger Paused", "2-hour reminders paused for today.")

    def _handle_summary_error(self, outcome: SummaryOutcome) -> None:
        self._notify("Summary Retrying Soon", f"{outcome.sheet_date}: {outcome.message}")
        self.ui_queue.put(("refresh_dashboard", None))

    def _notify(self, title: str, message: str) -> None:
        self.ui_queue.put(("notify", (title, message)))

    def _build_tray(self) -> pystray.Icon:
        menu = pystray.Menu(
            pystray.MenuItem("Open Dashboard", lambda _i, _m: self.ui_queue.put(("open_dashboard", None)), default=True),
            pystray.MenuItem("Log Work Now", lambda _i, _m: self.ui_queue.put(("manual_popup", None))),
            pystray.MenuItem("Show Previous Day Summary", lambda _i, _m: self._trigger_prepare_pending_async()),
            pystray.MenuItem("Summarize Today Now", lambda _i, _m: self._trigger_summarize_today_async()),
            pystray.MenuItem(
                "Pause Reminders Today",
                self._toggle_pause_today,
                checked=lambda _item: self._is_paused_today(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", lambda _i, _m: self.ui_queue.put(("quit", None))),
        )
        return pystray.Icon(
            "daily_work_logger",
            create_tray_image(),
            "Daily Work Logger",
            menu,
        )

    def _trigger_prepare_pending_async(self) -> None:
        def _worker() -> None:
            settings = self._get_settings()
            today_iso = datetime.now().strftime("%Y-%m-%d")
            outcomes = prepare_pending_past_summaries(settings, self.db, today_iso)
            for o in outcomes:
                if not o.success:
                    self._notify("Summary Error", f"{o.sheet_date}: {o.message}")

            ready = self.db.get_ready_past_summaries(today_iso)
            if ready:
                self.scheduler.clear_morning_snooze(ready[0].work_date)
                self.scheduler.set_popup_open(True)
                self.ui_queue.put(("morning_copy_popup", ready[0]))
            else:
                self._notify("Daily Work Logger", "No pending previous working day summaries found.")
            self.ui_queue.put(("refresh_dashboard", None))

        threading.Thread(target=_worker, daemon=True).start()

    def _trigger_summarize_today_async(self) -> None:
        def _worker() -> None:
            settings = self._get_settings()
            today_iso = datetime.now().strftime("%Y-%m-%d")
            outcome = generate_summary_for_date(settings, self.db, today_iso)
            if not outcome.success:
                self._notify("Cannot Summarize Today", outcome.message)
                self.ui_queue.put(("refresh_dashboard", None))
                return
            rec = self.db.get_summary_record(today_iso)
            if rec is not None:
                self.scheduler.set_popup_open(True)
                self.ui_queue.put(("morning_copy_popup", rec))
            self.ui_queue.put(("refresh_dashboard", None))

        threading.Thread(target=_worker, daemon=True).start()

    def _regenerate_summary_async(
        self,
        work_date: str,
        callback: Callable[[str, Optional[str]], None],
    ) -> None:
        def _worker() -> None:
            settings = self._get_settings()
            outcome = generate_summary_for_date(settings, self.db, work_date)
            self.ui_queue.put(("regen_done", (callback, outcome.summary_text, None if outcome.success else outcome.message)))

        threading.Thread(target=_worker, daemon=True).start()

    def _handle_popup_save(self, due: DueSlot, note: str) -> None:
        self._active_popup = None
        if due.slot_time == "__manual__":
            self.db.add_manual_log(due.work_date, note)
            self.scheduler.set_popup_open(False)
            logger.info("Saved manual note for %s", due.work_date)
        else:
            self.db.save_slot_log(
                due.work_date,
                due.slot_time,
                note,
                covered_slots=due.covered_slots,
            )
            self.scheduler.clear_snooze(due.slot_time)
            logger.info("Saved slot %s for %s", due.slot_time, due.work_date)
        self.ui_queue.put(("refresh_dashboard", None))

    def _handle_popup_snooze(self, due: DueSlot, minutes: int) -> None:
        self._active_popup = None
        if due.slot_time == "__manual__":
            self.scheduler.set_popup_open(False)
            return
        until = self.scheduler.snooze_slot(due.slot_time, minutes)
        self._notify(
            "Reminder Snoozed",
            f"Will remind you again in {minutes} min (at {until.strftime('%H:%M')}).",
        )

    def _handle_popup_skip(self, due: DueSlot) -> None:
        self._active_popup = None
        if due.slot_time == "__manual__":
            self.scheduler.set_popup_open(False)
            return
        self.db.skip_slot_log(due.work_date, due.slot_time, covered_slots=due.covered_slots)
        self.scheduler.clear_snooze(due.slot_time)
        logger.info("Skipped slot %s for %s", due.slot_time, due.work_date)
        self.ui_queue.put(("refresh_dashboard", None))

    def _handle_morning_done(self, work_date: str, final_text: str) -> None:
        self._active_popup = None
        self.db.mark_summary_completed(work_date, final_text)
        self.scheduler.clear_morning_snooze(work_date)
        self.ui_queue.put(("refresh_dashboard", None))
        self.scheduler.wake_now()

    def _handle_morning_snooze(self, work_date: str, minutes: int) -> None:
        self._active_popup = None
        until = self.scheduler.snooze_morning_copy(work_date, minutes)
        self._notify(
            "Copy Reminder Snoozed",
            f"Will show yesterday's summary again in {minutes} min (at {until.strftime('%H:%M')}).",
        )

    def _close_preview_morning(self) -> None:
        self._active_popup = None
        self.scheduler.set_popup_open(False)

    def _show_checkin_popup(self, due: DueSlot) -> None:
        if self._active_popup is not None and self._active_popup.winfo_exists():
            self._active_popup.lift()
            self._active_popup.focus_force()
            return

        saved_count = len(self.db.get_saved_logs_for_date(due.work_date))
        self._active_popup = CheckInPopup(
            self.root,
            due=due,
            existing_notes_count=saved_count,
            on_save=self._handle_popup_save,
            on_snooze=self._handle_popup_snooze,
            on_skip=self._handle_popup_skip,
        )

    def _show_morning_copy_popup(self, summary: DailySummary, *, is_preview: bool = False) -> None:
        if self._active_popup is not None and self._active_popup.winfo_exists():
            self._active_popup.lift()
            self._active_popup.focus_force()
            return

        settings = self._get_settings()
        self._active_popup = MorningCopyPopup(
            self.root,
            summary=summary,
            sheet_url=settings.google_sheet_url,
            on_mark_done=(
                (lambda _wd, _txt: self._close_preview_morning())
                if is_preview
                else self._handle_morning_done
            ),
            on_snooze=(
                (lambda _wd, _m: self._close_preview_morning())
                if is_preview
                else self._handle_morning_snooze
            ),
            on_regenerate=None if is_preview else self._regenerate_summary_async,
        )

    def _open_dashboard(self) -> None:
        if self._dashboard is not None and self._dashboard.winfo_exists():
            self._dashboard.refresh_view()
            self._dashboard.lift()
            self._dashboard.focus_force()
            return

        settings = self._get_settings()
        self._dashboard = DashboardWindow(
            self.root,
            db=self.db,
            sheet_url=settings.google_sheet_url,
            missing_config=settings.missing_credentials(),
            on_add_manual_note=lambda text: self.db.add_manual_log(
                datetime.now().strftime("%Y-%m-%d"), text
            ),
            on_prepare_pending=self._trigger_prepare_pending_async,
            on_summarize_today=self._trigger_summarize_today_async,
            on_test_popup=lambda: self.ui_queue.put(("manual_popup", None)),
        )

    def _process_ui_queue(self) -> None:
        try:
            while True:
                action, payload = self.ui_queue.get_nowait()
                if action == "due_popup":
                    if self._is_paused_today():
                        self.scheduler.set_popup_open(False)
                    else:
                        self._show_checkin_popup(payload)
                elif action == "morning_copy_popup":
                    self._show_morning_copy_popup(payload)
                elif action == "test_morning_popup":
                    today_iso = datetime.now().strftime("%Y-%m-%d")
                    ready = self.db.get_ready_past_summaries(today_iso)
                    self.scheduler.set_popup_open(True)
                    if ready:
                        self._show_morning_copy_popup(ready[0], is_preview=False)
                    else:
                        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
                        sample = DailySummary(
                            work_date=yesterday,
                            status="ready",
                            formatted_summary="- understand the cpt , sft , rlhf , rlsf\n- understand LoRA and QLoRA",
                            updated_at=None,
                            error=None,
                        )
                        self._show_morning_copy_popup(sample, is_preview=True)
                elif action == "manual_popup":
                    now = datetime.now()
                    manual_due = DueSlot(
                        work_date=now.strftime("%Y-%m-%d"),
                        slot_time="__manual__",
                        covered_slots=[],
                        window_label="Quick Log",
                    )
                    self.scheduler.set_popup_open(True)
                    self._show_checkin_popup(manual_due)
                elif action == "regen_done":
                    cb, new_text, err = payload
                    cb(new_text, err)
                elif action == "open_dashboard":
                    self._open_dashboard()
                elif action == "refresh_dashboard":
                    if self._dashboard is not None and self._dashboard.winfo_exists():
                        self._dashboard.refresh_view()
                elif action == "notify":
                    title, msg = payload
                    if self._tray is not None:
                        try:
                            self._tray.notify(msg, title)
                        except Exception:
                            logger.debug("Tray notify skipped", exc_info=True)
                elif action == "quit":
                    self._shutdown()
                    return
        except queue.Empty:
            pass
        self.root.after(200, self._process_ui_queue)

    def _start_ipc_server(self) -> None:
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(("127.0.0.1", 0))
            srv.listen(5)
            port = srv.getsockname()[1]
            self._ipc_socket = srv
            self._ipc_port_file.write_text(str(port), encoding="utf-8")

            def _accept_loop() -> None:
                while True:
                    try:
                        conn, _ = srv.accept()
                    except OSError:
                        break
                    with conn:
                        data = conn.recv(256).decode("utf-8", errors="ignore")
                        if "OPEN_DASHBOARD" in data:
                            self.ui_queue.put(("open_dashboard", None))

            threading.Thread(target=_accept_loop, name="IPCListener", daemon=True).start()
        except OSError:
            logger.debug("Could not start local IPC listener", exc_info=True)

    def _shutdown(self) -> None:
        logger.info("Shutting down Daily Work Logger")
        self.scheduler.stop()
        if self._ipc_socket is not None:
            try:
                self._ipc_socket.close()
            except OSError:
                pass
        if self._ipc_port_file.exists():
            try:
                self._ipc_port_file.unlink()
            except OSError:
                pass
        if self._tray is not None:
            try:
                self._tray.stop()
            except Exception:
                pass
        self.root.quit()
        self.root.destroy()

    def run(self) -> None:
        self._start_ipc_server()
        self._tray = self._build_tray()
        self._tray.run_detached()
        self.scheduler.start()
        self.root.after(200, self._process_ui_queue)
        logger.info("Daily Work Logger started (slots=%s)", self.settings.popup_slots)
        self.root.mainloop()


def _run_cli_summarize(settings: Settings, db: WorkLogDB, target_date: Optional[str]) -> int:
    if target_date:
        outcome = generate_summary_for_date(settings, db, target_date)
        print(outcome.message)
        if outcome.summary_text:
            print(outcome.summary_text)
        return 0 if outcome.success else 1

    today_iso = datetime.now().strftime("%Y-%m-%d")
    outcomes = prepare_pending_past_summaries(settings, db, today_iso)
    if not outcomes:
        print("No pending previous working days found.")
        return 0
    for outcome in outcomes:
        print(outcome.message)
        if outcome.summary_text:
            print(outcome.summary_text)
    return 0 if all(o.success for o in outcomes) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Daily Work Logger")
    parser.add_argument("--open-dashboard", action="store_true", help="Open dashboard on launch or focus running instance")
    parser.add_argument("--test-popup", action="store_true", help="Open a test 2-hour check-in popup immediately")
    parser.add_argument("--test-morning", action="store_true", help="Open a test morning copy popup immediately")
    parser.add_argument("--prepare-pending", action="store_true", help="Generate AI summaries for pending past days")
    parser.add_argument("--summarize-date", metavar="YYYY-MM-DD", help="Generate AI summary for a specific date")
    parser.add_argument("--test-ai", action="store_true", help="Send a sample note to OpenRouter and print bullets")
    args = parser.parse_args()

    settings = load_settings(APP_DIR / ".env")
    setup_logging(settings.log_path)
    db = WorkLogDB(settings.db_path)

    if args.test_ai:
        from db import SlotLog

        sample_logs = [
            SlotLog(1, "2026-12-03", "11:00", "saved", "reviewed backend API folder structure with team", "", ""),
            SlotLog(2, "2026-12-03", "15:00", "saved", "studied LoRA and QLoRA finetuning, solved 1 leetcode", "", ""),
        ]
        summary = summarize_day_logs(
            api_key=settings.openrouter_api_key,
            model=settings.openrouter_model,
            sheet_date="03/12/2026",
            logs=sample_logs,
        )
        print(summary)
        return 0

    if args.prepare_pending or args.summarize_date:
        return _run_cli_summarize(settings, db, args.summarize_date)

    mutex = acquire_single_instance_lock()
    if mutex is None:
        if args.open_dashboard:
            sent = send_open_dashboard_signal(settings.app_dir / "data" / "ipc.port")
            if not sent and sys.platform == "win32":
                ctypes.windll.user32.MessageBoxW(
                    None,
                    "Daily Work Logger is already running in your Windows system tray (near the clock).\n\n"
                    "Right-click the blue 'W' tray icon to Open Dashboard or Quit and reopen.",
                    "Daily Work Logger",
                    0x40,
                )
        logger.info("Another instance is already running; exiting.")
        return 0

    app = DailyWorkLoggerApp(
        show_test_popup=args.test_popup,
        show_test_morning=args.test_morning,
        show_dashboard=args.open_dashboard,
    )
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
