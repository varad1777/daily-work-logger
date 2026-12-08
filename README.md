# Daily Work Logger

A lightweight Windows desktop utility that reminds you every 2 hours to jot down what you worked on, saves notes locally in SQLite, and uses AI on the next working day morning to generate clean, copy-ready bullet points for your daily tracking sheet.

---

## Why This Exists

Many engineering teams require filling out a daily work tracking sheet (such as a shared Google Sheet), and it's easy to forget what you worked on by the end of the day—or shut down your laptop early before updating it.

This app runs quietly in your Windows system tray without requiring any cloud server, Google Cloud OAuth setup, or company workspace permissions:

1. **2-Hour Desktop Check-Ins (`Mon–Fri`):** Pops up on screen at `11:00`, `13:00`, `15:00`, `17:00`, and `18:00` with an auto-focused textbox (`Ctrl+Enter` to save), **Remind 5 min**, **Remind 10 min**, and **Skip**.
2. **Sleep & Missed-Slot Catch-Up:** If your laptop was locked or asleep over a slot, waking up displays one catch-up prompt covering the missed window.
3. **Weekend / Holiday Smart Carry-Over:** Popups pause on non-working days (Saturday & Sunday). On **Monday morning**, the app automatically prepares **Friday's** summary (or whichever last working day still has unsummarized notes).
4. **Morning AI Summary & Copy Popup:** When you open your laptop the next working day morning, it formats your rough notes into clean `- bullet` lines using **OpenRouter (`openrouter/free`)** and opens a copy-ready popup with:
   - Editable AI summary textbox
   - **Copy Bullets** & **Copy Date (`DD/MM/YYYY`)** buttons
   - **Open Sheet** button (launches directly in **Google Chrome**, with default-browser fallback)
   - **Regenerate**, **Remind 5/10 min**, and **Mark as Done (Pasted)** buttons
5. **System Tray & Desktop Shortcut:** Single-instance tray app (`W` icon near the clock) with a full Dashboard to add manual notes anytime, inspect history, or summarize today early.

---

## How It Works

```text
[Mon–Fri: 11:00, 13:00, 15:00, 17:00, 18:00]
   └── Always-on-top Check-In Popup
          ├── Save (Ctrl+Enter) ──▶ Local SQLite (data/worklog.db)
          ├── Remind 5 / 10 min ──▶ Re-prompts after snooze delay
          └── Skip              ──▶ Marks slot skipped

[Next Working Day Morning (e.g., Monday for Friday)]
   └── Background Scheduler detects unsummarized past working day
          └── Calls OpenRouter (openrouter/free)
                 └── Pops up Morning Copy Window:
                        [Copy Bullets]  [Copy Date]  [Open Sheet in Chrome]  [Mark as Done]
```

---

## Prerequisites

- **Windows 10 / 11**
- **Python 3.10+** (tested on Python 3.13)
- A free **OpenRouter API key** from [openrouter.ai/keys](https://openrouter.ai/keys)
- *(Optional)* **Google Chrome** for the 1-click **Open Sheet** button

---

## Getting Started

### 1. Clone the repository
```powershell
git clone https://github.com/<your-username>/daily-work-logger.git
cd daily-work-logger
```

### 2. Create a virtual environment and install dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

### 3. Configure `.env`
Copy `.env.example` to `.env`:
```powershell
copy .env.example .env
```

Edit `.env` and set your keys:
```env
OPENROUTER_API_KEY=sk-or-v1-your-key-here
OPENROUTER_MODEL=openrouter/free

# Optional: Direct URL so "Open Sheet" opens your sheet in Chrome
GOOGLE_SHEET_URL=https://docs.google.com/spreadsheets/d/your-sheet-id/edit

# Schedule (24-hour HH:MM format, Monday=0 ... Sunday=6)
WORK_START_TIME=09:00
POPUP_SLOTS=11:00,13:00,15:00,17:00,18:00
WORK_DAYS=0,1,2,3,4
```

### 4. Test before running in background
Verify OpenRouter summarization works with your key:
```powershell
.\.venv\Scripts\python.exe app.py --test-ai
```

Preview the popups:
```powershell
# Preview the 2-hour check-in popup
.\.venv\Scripts\python.exe app.py --test-popup

# Preview the morning copy popup
.\.venv\Scripts\python.exe app.py --test-morning
```

### 5. Start the app
Run silently in the Windows system tray:
```powershell
.\run.bat
```

### 6. Add Desktop Icon & Auto-Start on Windows Boot
Create both the **Daily Work Logger** Desktop shortcut and the **Windows Startup** auto-launch shortcut:
```powershell
.\.venv\Scripts\python.exe setup_autostart.py
```
- **Desktop shortcut:** Launches the app (or opens the Dashboard immediately if already running in the tray).
- **Startup shortcut:** Launches silently in the tray every time you shut down, restart, and log into Windows.
- Optional flags:
  - `--desktop-only` — create only the Desktop icon
  - `--startup-only` — create only the Startup auto-launch shortcut
  - `--remove` — remove both shortcuts

---

## Configuration Reference

| Variable | Default | Description |
| :--- | :--- | :--- |
| `OPENROUTER_API_KEY` | *(required)* | API key from OpenRouter used for daily bullet formatting |
| `OPENROUTER_MODEL` | `openrouter/free` | OpenRouter model identifier |
| `GOOGLE_SHEET_URL` | `""` *(optional)* | Direct link opened in Chrome when clicking **Open Sheet** |
| `WORK_START_TIME` | `09:00` | Start of workday shown in the first slot's time window |
| `POPUP_SLOTS` | `11:00,13:00,15:00,17:00,18:00` | Comma-separated 24-hour check-in times |
| `WORK_DAYS` | `0,1,2,3,4` | Active weekdays (`0`=Monday through `6`=Sunday) |

---

## CLI Commands

| Command | Action |
| :--- | :--- |
| `.\.venv\Scripts\python.exe app.py --open-dashboard` | Start app and open Dashboard (or focus running instance) |
| `.\.venv\Scripts\python.exe app.py --test-ai` | Run a sample summarization test against OpenRouter |
| `.\.venv\Scripts\python.exe app.py --test-popup` | Launch app and immediately show a check-in popup |
| `.\.venv\Scripts\python.exe app.py --test-morning` | Launch app and preview the morning copy popup |
| `.\.venv\Scripts\python.exe app.py --prepare-pending` | Summarize any pending previous working days in CLI |
| `.\.venv\Scripts\python.exe app.py --summarize-date YYYY-MM-DD` | Generate summary for a specific date in CLI |

---

## Google Sheets Paste Tip

When pasting multi-line bullet points into Google Sheets, **double-click the target cell (or press `F2`)** before pressing `Ctrl+V`. Pasting while only selecting the outer cell splits each line across multiple rows, whereas editing inside the cell keeps all bullets cleanly together.

---

## Running Unit Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -t . -v
```

---

## Project Structure

```text
daily-work-logger/
├── app.py               # Entry point, Windows tray icon, single-instance IPC, CLI flags
├── config.py            # .env configuration loader
├── db.py                # SQLite persistence for 2-hour logs and summary state
├── ai_summarizer.py     # OpenRouter client and bullet-point cleanup parser
├── sync_service.py      # Pending-day summary preparation orchestrator
├── scheduler.py         # Background scheduler (2h slots, snooze, sleep catch-up, morning copy)
├── popup_ui.py          # CustomTkinter CheckInPopup, MorningCopyPopup, DashboardWindow, Chrome launcher
├── setup_autostart.py   # Creates/removes Windows Startup & Desktop shortcuts
├── run.bat              # Silent Windows background launcher (pythonw.exe)
├── requirements.txt     # Python dependencies
├── .env.example         # Environment variable template
└── tests/
    └── test_core.py     # Unit tests (DB, scheduler, AI parser, IPC, Chrome launcher, UI)
```

---

## Troubleshooting

- **Tray icon or logs:** Check `data/app.log` for runtime logs, schedule ticks, or OpenRouter errors.
- **Desktop icon says an older instance is running:** Right-click the blue **`W`** icon in your Windows system tray (near the clock, or inside the `^` overflow tray), click **Quit**, and double-click the Desktop shortcut again.
- **OpenRouter rate-limit on free tier:** If the morning Wi-Fi isn't ready or a free upstream model is temporarily busy, the scheduler automatically retries every 60 seconds and you can click **Regenerate** inside the popup anytime.
