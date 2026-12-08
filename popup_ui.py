"""CustomTkinter desktop popups: 2-hour check-in, morning copy popup, and dashboard."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional

import customtkinter as ctk

from db import DailySummary, SlotLog, WorkLogDB
from scheduler import DueSlot

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


def find_chrome_executable() -> Optional[Path]:
    """Locate Google Chrome executable on Windows without failing on missing registry keys."""
    for name in ("chrome", "chrome.exe"):
        found = shutil.which(name)
        if found and Path(found).exists():
            return Path(found)

    candidates = [
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / r"Google\Chrome\Application\chrome.exe",
    ]
    for path in candidates:
        if str(path) and path.exists():
            return path

    if sys.platform == "win32":
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe") as key:
                    val, _ = winreg.QueryValueEx(key, "")
                    if val and Path(val).exists():
                        return Path(val)
            except OSError:
                continue
    return None


def open_url_in_chrome(url: str) -> bool:
    """Open url in Google Chrome if installed, falling back to the default browser."""
    chrome = find_chrome_executable()
    if chrome is not None:
        subprocess.Popen([str(chrome), url])
        return True
    webbrowser.open(url)
    return False


def _center_window(win: ctk.CTkToplevel, width: int, height: int) -> None:
    win.update_idletasks()
    screen_w = win.winfo_screenwidth()
    screen_h = win.winfo_screenheight()
    x = max(0, (screen_w - width) // 2)
    y = max(0, (screen_h - height) // 2)
    win.geometry(f"{width}x{height}+{x}+{y}")


class CheckInPopup(ctk.CTkToplevel):
    """Always-on-top desktop prompt for capturing 2-hour work progress."""

    def __init__(
        self,
        master: ctk.CTk,
        *,
        due: DueSlot,
        existing_notes_count: int,
        on_save: Callable[[DueSlot, str], None],
        on_snooze: Callable[[DueSlot, int], None],
        on_skip: Callable[[DueSlot], None],
    ) -> None:
        super().__init__(master)
        self.due = due
        self._on_save = on_save
        self._on_snooze = on_snooze
        self._on_skip = on_skip
        self._closed = False

        self.title("Daily Work Check-In")
        self.resizable(False, False)
        _center_window(self, 520, 380)

        self.attributes("-topmost", True)
        self.protocol("WM_DELETE_WINDOW", self._handle_window_close)

        container = ctk.CTkFrame(self, corner_radius=12)
        container.pack(fill="both", expand=True, padx=16, pady=16)

        header_row = ctk.CTkFrame(container, fg_color="transparent")
        header_row.pack(fill="x", padx=16, pady=(14, 4))

        ctk.CTkLabel(
            header_row,
            text="What did you work on?",
            font=ctk.CTkFont(size=19, weight="bold"),
        ).pack(side="left")

        badge_text = f"{due.slot_time}  |  {WorkLogDB.format_sheet_date(due.work_date)}"
        ctk.CTkLabel(
            header_row,
            text=badge_text,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color="#1f538d",
            corner_radius=6,
            padx=8,
            pady=3,
        ).pack(side="right")

        subtitle = f"Time window: {due.window_label}   •   Notes saved today: {existing_notes_count}"
        ctk.CTkLabel(
            container,
            text=subtitle,
            font=ctk.CTkFont(size=12),
            text_color="#9ca3af",
            anchor="w",
        ).pack(fill="x", padx=16, pady=(0, 10))

        self.textbox = ctk.CTkTextbox(
            container,
            height=165,
            font=ctk.CTkFont(size=14),
            wrap="word",
            border_width=1,
        )
        self.textbox.pack(fill="both", expand=True, padx=16, pady=(0, 6))
        self.textbox.bind("<Control-Return>", self._handle_ctrl_enter)

        self.error_label = ctk.CTkLabel(
            container,
            text="",
            font=ctk.CTkFont(size=12),
            text_color="#f87171",
            anchor="w",
        )
        self.error_label.pack(fill="x", padx=16, pady=(0, 6))

        btn_row = ctk.CTkFrame(container, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(2, 14))

        ctk.CTkButton(
            btn_row,
            text="Save (Ctrl+Enter)",
            fg_color="#16a34a",
            hover_color="#15803d",
            width=145,
            height=36,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._handle_save,
        ).pack(side="left")

        ctk.CTkButton(
            btn_row,
            text="Remind 5 min",
            fg_color="#374151",
            hover_color="#4b5563",
            width=105,
            height=36,
            command=lambda: self._handle_snooze(5),
        ).pack(side="left", padx=(8, 0))

        ctk.CTkButton(
            btn_row,
            text="Remind 10 min",
            fg_color="#374151",
            hover_color="#4b5563",
            width=110,
            height=36,
            command=lambda: self._handle_snooze(10),
        ).pack(side="left", padx=(8, 0))

        ctk.CTkButton(
            btn_row,
            text="Skip",
            fg_color="transparent",
            border_width=1,
            border_color="#4b5563",
            hover_color="#374151",
            width=70,
            height=36,
            command=self._handle_skip,
        ).pack(side="right")

        self.lift()
        self.focus_force()
        self.after(60, self.textbox.focus_set)

    def _handle_ctrl_enter(self, _event) -> str:
        self._handle_save()
        return "break"

    def _handle_save(self) -> None:
        if self._closed:
            return
        text = self.textbox.get("1.0", "end").strip()
        if not text:
            self.error_label.configure(text="Write a short note, or click Remind 5/10 min or Skip.")
            return
        self._closed = True
        self.destroy()
        self._on_save(self.due, text)

    def _handle_snooze(self, minutes: int) -> None:
        if self._closed:
            return
        self._closed = True
        self.destroy()
        self._on_snooze(self.due, minutes)

    def _handle_skip(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.destroy()
        self._on_skip(self.due)

    def _handle_window_close(self) -> None:
        self._handle_snooze(5)


class MorningCopyPopup(ctk.CTkToplevel):
    """Morning popup showing AI-polished previous-day work ready to copy into the sheet."""

    def __init__(
        self,
        master: ctk.CTk,
        *,
        summary: DailySummary,
        sheet_url: str,
        on_mark_done: Callable[[str, str], None],
        on_snooze: Callable[[str, int], None],
        on_regenerate: Optional[Callable[[str, Callable[[str, Optional[str]], None]], None]] = None,
    ) -> None:
        super().__init__(master)
        self.summary = summary
        self.sheet_url = sheet_url
        self._on_mark_done = on_mark_done
        self._on_snooze = on_snooze
        self._on_regenerate = on_regenerate
        self._closed = False

        dt = datetime.strptime(summary.work_date, "%Y-%m-%d")
        self.sheet_date = dt.strftime("%d/%m/%Y")
        day_label = dt.strftime("%d/%m/%Y (%A)")

        self.title("Work Summary Ready to Paste")
        self.resizable(False, False)
        _center_window(self, 580, 460)

        self.attributes("-topmost", True)
        self.protocol("WM_DELETE_WINDOW", self._handle_window_close)

        container = ctk.CTkFrame(self, corner_radius=12)
        container.pack(fill="both", expand=True, padx=16, pady=16)

        header_row = ctk.CTkFrame(container, fg_color="transparent")
        header_row.pack(fill="x", padx=16, pady=(14, 4))

        ctk.CTkLabel(
            header_row,
            text="Previous Working Day Summary",
            font=ctk.CTkFont(size=18, weight="bold"),
        ).pack(side="left")

        ctk.CTkLabel(
            header_row,
            text=day_label,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color="#166534",
            corner_radius=6,
            padx=10,
            pady=3,
        ).pack(side="right")

        ctk.CTkLabel(
            container,
            text="Review or edit below, copy into your Google Sheet, then click Mark as Done.",
            font=ctk.CTkFont(size=12),
            text_color="#9ca3af",
            anchor="w",
        ).pack(fill="x", padx=16, pady=(0, 8))

        self.textbox = ctk.CTkTextbox(
            container,
            height=205,
            font=ctk.CTkFont(size=14),
            wrap="word",
            border_width=1,
        )
        self.textbox.pack(fill="both", expand=True, padx=16, pady=(0, 6))
        self.textbox.insert("1.0", summary.formatted_summary)

        ctk.CTkLabel(
            container,
            text="Tip: Double-click the Task cell (or press F2) in Google Sheets before Ctrl+V so all bullets stay in one cell.",
            font=ctk.CTkFont(size=11),
            text_color="#93c5fd",
            anchor="w",
        ).pack(fill="x", padx=16, pady=(0, 4))

        self.status_label = ctk.CTkLabel(
            container,
            text="",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#4ade80",
            anchor="w",
        )
        self.status_label.pack(fill="x", padx=16, pady=(0, 6))

        # Copy / Sheet row
        copy_row = ctk.CTkFrame(container, fg_color="transparent")
        copy_row.pack(fill="x", padx=16, pady=(0, 8))

        ctk.CTkButton(
            copy_row,
            text="Copy Bullets",
            fg_color="#2563eb",
            hover_color="#1d4ed8",
            width=130,
            height=36,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._copy_bullets,
        ).pack(side="left")

        ctk.CTkButton(
            copy_row,
            text=f"Copy Date ({self.sheet_date})",
            fg_color="#374151",
            hover_color="#4b5563",
            width=165,
            height=36,
            command=self._copy_date,
        ).pack(side="left", padx=(8, 0))

        if self.sheet_url:
            ctk.CTkButton(
                copy_row,
                text="Open Sheet",
                fg_color="#0f766e",
                hover_color="#115e59",
                width=110,
                height=36,
                command=self._open_sheet,
            ).pack(side="left", padx=(8, 0))

        if self._on_regenerate is not None:
            self.regen_btn = ctk.CTkButton(
                copy_row,
                text="Regenerate",
                fg_color="transparent",
                border_width=1,
                border_color="#4b5563",
                hover_color="#374151",
                width=95,
                height=36,
                command=self._handle_regenerate,
            )
            self.regen_btn.pack(side="right")

        # Done / Snooze row
        action_row = ctk.CTkFrame(container, fg_color="transparent")
        action_row.pack(fill="x", padx=16, pady=(0, 14))

        ctk.CTkButton(
            action_row,
            text="Mark as Done (Pasted)",
            fg_color="#16a34a",
            hover_color="#15803d",
            width=185,
            height=36,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._handle_done,
        ).pack(side="left")

        ctk.CTkButton(
            action_row,
            text="Remind 5 min",
            fg_color="#374151",
            hover_color="#4b5563",
            width=115,
            height=36,
            command=lambda: self._handle_snooze(5),
        ).pack(side="right", padx=(8, 0))

        ctk.CTkButton(
            action_row,
            text="Remind 10 min",
            fg_color="#374151",
            hover_color="#4b5563",
            width=115,
            height=36,
            command=lambda: self._handle_snooze(10),
        ).pack(side="right")

        self.lift()
        self.focus_force()

    def _copy_to_clipboard(self, value: str) -> None:
        self.clipboard_clear()
        self.clipboard_append(value)
        self.update()

    def _copy_bullets(self) -> None:
        text = self.textbox.get("1.0", "end").strip()
        if not text:
            self.status_label.configure(text="Nothing to copy.", text_color="#f87171")
            return
        self._copy_to_clipboard(text)
        self.status_label.configure(
            text="Bullets copied to clipboard! Paste into your sheet, then click Mark as Done.",
            text_color="#4ade80",
        )

    def _copy_date(self) -> None:
        self._copy_to_clipboard(self.sheet_date)
        self.status_label.configure(text=f"Date '{self.sheet_date}' copied!", text_color="#4ade80")

    def _open_sheet(self) -> None:
        if self.sheet_url:
            opened_chrome = open_url_in_chrome(self.sheet_url)
            browser_name = "Chrome" if opened_chrome else "your default browser"
            self.status_label.configure(text=f"Opened Google Sheet in {browser_name}.", text_color="#93c5fd")

    def _handle_regenerate(self) -> None:
        if self._on_regenerate is None:
            return
        self.regen_btn.configure(state="disabled", text="Working...")
        self.status_label.configure(text="Regenerating summary via OpenRouter...", text_color="#93c5fd")

        def _done(new_text: str, err: Optional[str]) -> None:
            if not self.winfo_exists() or self._closed:
                return
            self.regen_btn.configure(state="normal", text="Regenerate")
            if err:
                self.status_label.configure(text=f"Regenerate failed: {err}", text_color="#f87171")
            else:
                self.textbox.delete("1.0", "end")
                self.textbox.insert("1.0", new_text)
                self.status_label.configure(text="Summary regenerated!", text_color="#4ade80")

        self._on_regenerate(self.summary.work_date, _done)

    def _handle_done(self) -> None:
        if self._closed:
            return
        final_text = self.textbox.get("1.0", "end").strip()
        self._closed = True
        self.destroy()
        self._on_mark_done(self.summary.work_date, final_text)

    def _handle_snooze(self, minutes: int) -> None:
        if self._closed:
            return
        self._closed = True
        self.destroy()
        self._on_snooze(self.summary.work_date, minutes)

    def _handle_window_close(self) -> None:
        self._handle_snooze(5)


class DashboardWindow(ctk.CTkToplevel):
    """Status, manual note entry, and summary copy window opened from the system tray."""

    def __init__(
        self,
        master: ctk.CTk,
        *,
        db: WorkLogDB,
        sheet_url: str,
        missing_config: List[str],
        on_add_manual_note: Callable[[str], None],
        on_prepare_pending: Callable[[], None],
        on_summarize_today: Callable[[], None],
        on_test_popup: Callable[[], None],
    ) -> None:
        super().__init__(master)
        self.db = db
        self.sheet_url = sheet_url
        self._on_add_manual_note = on_add_manual_note
        self._on_prepare_pending = on_prepare_pending
        self._on_summarize_today = on_summarize_today
        self._on_test_popup = on_test_popup

        self.title("Daily Work Logger")
        _center_window(self, 720, 580)
        self.minsize(640, 500)
        self.lift()
        self.focus_force()

        main = ctk.CTkFrame(self, fg_color="transparent")
        main.pack(fill="both", expand=True, padx=16, pady=16)

        if missing_config:
            warn = ctk.CTkFrame(main, fg_color="#7f1d1d", corner_radius=8)
            warn.pack(fill="x", pady=(0, 10))
            ctk.CTkLabel(
                warn,
                text="Setup incomplete: " + " | ".join(missing_config),
                font=ctk.CTkFont(size=12, weight="bold"),
                wraplength=660,
                justify="left",
            ).pack(padx=12, pady=8, anchor="w")

        add_frame = ctk.CTkFrame(main, corner_radius=10)
        add_frame.pack(fill="x", pady=(0, 12))

        ctk.CTkLabel(
            add_frame,
            text=f"Log Work Now ({datetime.now().strftime('%d/%m/%Y')})",
            font=ctk.CTkFont(size=15, weight="bold"),
        ).pack(anchor="w", padx=14, pady=(10, 6))

        input_row = ctk.CTkFrame(add_frame, fg_color="transparent")
        input_row.pack(fill="x", padx=14, pady=(0, 12))

        self.manual_entry = ctk.CTkEntry(
            input_row,
            placeholder_text="Add a quick task note anytime (e.g., before closing laptop early)...",
            height=36,
        )
        self.manual_entry.pack(side="left", fill="x", expand=True)
        self.manual_entry.bind("<Return>", lambda _e: self._submit_manual())

        ctk.CTkButton(
            input_row,
            text="Add Note",
            width=100,
            height=36,
            command=self._submit_manual,
        ).pack(side="left", padx=(8, 0))

        self.logs_box = ctk.CTkTextbox(main, font=ctk.CTkFont(size=13), wrap="word")
        self.logs_box.pack(fill="both", expand=True, pady=(0, 8))

        self.dash_status = ctk.CTkLabel(
            main,
            text="",
            font=ctk.CTkFont(size=12),
            text_color="#4ade80",
            anchor="w",
        )
        self.dash_status.pack(fill="x", pady=(0, 8))

        actions = ctk.CTkFrame(main, fg_color="transparent")
        actions.pack(fill="x")

        ctk.CTkButton(
            actions,
            text="Open Pending Summary",
            fg_color="#16a34a",
            hover_color="#15803d",
            command=self._on_prepare_pending,
        ).pack(side="left")

        ctk.CTkButton(
            actions,
            text="Summarize Today Now",
            fg_color="#2563eb",
            hover_color="#1d4ed8",
            command=self._on_summarize_today,
        ).pack(side="left", padx=(8, 0))

        ctk.CTkButton(
            actions,
            text="Copy Latest Summary",
            fg_color="#374151",
            hover_color="#4b5563",
            command=self._copy_latest_summary,
        ).pack(side="left", padx=(8, 0))

        if self.sheet_url:
            ctk.CTkButton(
                actions,
                text="Open Sheet",
                fg_color="#0f766e",
                hover_color="#115e59",
                width=95,
                command=self._open_sheet_from_dashboard,
            ).pack(side="left", padx=(8, 0))

        ctk.CTkButton(
            actions,
            text="Test Popup",
            fg_color="#374151",
            hover_color="#4b5563",
            width=90,
            command=self._on_test_popup,
        ).pack(side="right")

        ctk.CTkButton(
            actions,
            text="Refresh",
            fg_color="transparent",
            border_width=1,
            border_color="#4b5563",
            width=75,
            command=self.refresh_view,
        ).pack(side="right", padx=(0, 8))

        self.refresh_view()

    def _open_sheet_from_dashboard(self) -> None:
        opened_chrome = open_url_in_chrome(self.sheet_url)
        browser_name = "Chrome" if opened_chrome else "default browser"
        self.dash_status.configure(text=f"Opened Google Sheet in {browser_name}.", text_color="#93c5fd")

    def _submit_manual(self) -> None:
        text = self.manual_entry.get().strip()
        if not text:
            return
        self.manual_entry.delete(0, "end")
        self._on_add_manual_note(text)
        self.dash_status.configure(text="Note added for today.", text_color="#4ade80")
        self.refresh_view()

    def _copy_latest_summary(self) -> None:
        summaries = self.db.get_recent_summaries(limit=5)
        for item in summaries:
            if item.formatted_summary.strip():
                self.clipboard_clear()
                self.clipboard_append(item.formatted_summary.strip())
                self.update()
                self.dash_status.configure(
                    text=f"Copied summary for {WorkLogDB.format_sheet_date(item.work_date)}!",
                    text_color="#4ade80",
                )
                return
        self.dash_status.configure(text="No generated summaries found yet.", text_color="#f87171")

    def refresh_view(self) -> None:
        today_iso = datetime.now().strftime("%Y-%m-%d")
        today_logs: List[SlotLog] = self.db.get_all_logs_for_date(today_iso)
        needing_ai = self.db.get_past_dates_needing_summary(today_iso)
        ready_list = self.db.get_ready_past_summaries(today_iso)
        recent_summaries: List[DailySummary] = self.db.get_recent_summaries(limit=8)

        lines: List[str] = []
        lines.append(f"=== TODAY ({WorkLogDB.format_sheet_date(today_iso)}) ===")
        if not today_logs:
            lines.append("No notes logged yet today.")
        else:
            for item in today_logs:
                if item.status == "skipped":
                    lines.append(f"[{item.slot_time}] (skipped)")
                else:
                    lines.append(f"[{item.slot_time}] {item.note}")

        lines.append("")
        lines.append("=== PENDING PREVIOUS DAYS ===")
        if not needing_ai and not ready_list:
            lines.append("None — all previous working days are done.")
        else:
            for r in ready_list:
                lines.append(f"- {WorkLogDB.format_sheet_date(r.work_date)} (AI summary ready to copy)")
            for d in needing_ai:
                d_logs = self.db.get_saved_logs_for_date(d)
                lines.append(f"- {WorkLogDB.format_sheet_date(d)} ({len(d_logs)} note(s), awaiting AI summary)")

        lines.append("")
        lines.append("=== RECENT AI SUMMARIES ===")
        if not recent_summaries:
            lines.append("No AI summaries generated yet.")
        else:
            for s in recent_summaries:
                s_date = WorkLogDB.format_sheet_date(s.work_date)
                if s.status == "failed":
                    lines.append(f"[FAILED] {s_date} -> {s.error}")
                else:
                    tag = "READY TO COPY" if s.status == "ready" else "DONE"
                    lines.append(f"[{tag}] {s_date}")
                    for b in s.formatted_summary.splitlines():
                        lines.append(f"    {b}")

        self.logs_box.configure(state="normal")
        self.logs_box.delete("1.0", "end")
        self.logs_box.insert("1.0", "\n".join(lines))
        self.logs_box.configure(state="disabled")
