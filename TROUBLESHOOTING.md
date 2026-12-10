# AURIX AI 1.0.0 — Troubleshooting Guide

---

## 1. Gemini Live Connection Fails or Shows Offline

- **Missing/Placeholder Key:** Check Settings (`Gemini API Key (Protected)`). If it says `Not configured`, open your local `.env` (`%LocalAppData%\AURIX\.env` for installed builds or project root `.env` from source) and set `GEMINI_API_KEY=...`.
- **Offline Mode Enabled:** Look at the top header bar (`MODE: OFFLINE`). Uncheck **Offline Mode** in **Settings** and save to allow Gemini Live cloud connections again.
- **No Internet / API Error:** AURIX gracefully switches errors to the status banner without crashing. Local app launches, file/spreadsheet tools, M6 SQLite memory, and M9 health tools continue working offline.

---

## 2. Audio, Microphone, or Wake Word Issues

- Run `.\.venv\Scripts\python.exe main.py --list-devices` from source, or select specific devices in **Settings -> Input Microphone / Output Speaker**.
- If **Hey Aurix** triggers rarely or too often, adjust **Wake Sensitivity (%)** in **Settings**, or activate instantly with `Ctrl+Alt+A` (Push-To-Talk / Global Hotkey).
- Acoustic Echo Cancellation (AEC) and half-duplex/full-duplex modes are configurable via `.env` (`AURIX_DUPLEX_MODE=half_duplex` or `full_duplex`).

---

## 3. Application Discovery Misses a Desktop App

- AURIX searches `Get-StartApps` (Microsoft Store AppUserModelIDs), Start Menu shortcuts, Registry keys, `Program Files`, and `AURIX_APP_DIRS` with a TTL cache.
- Add custom portable app directories in `.env` as `AURIX_APP_DIRS=C:\CustomApps;D:\Tools` and retry `open_app` with cache refresh.
- On slow Windows systems where `Get-StartApps` PowerShell cold starts take >12s, opening an app a second time uses the warm cache cleanly.

---

## 4. Playwright Browser Automation Fails

- Ensure browsers are installed for Playwright when running from source:
  ```powershell
  .\.venv\Scripts\python.exe -m playwright install chromium
  ```
- Choose an installed system browser (`auto`, `chrome`, `edge`, `brave`, `chromium`) in **Settings -> Preferred Browser**.

---

## 5. Crash Reports & Diagnostics

- Unhandled exceptions write secret-redacted reports to `workspace/crash_reports/aurix_crash_<timestamp>.log` (or `%LocalAppData%\AURIX\workspace\crash_reports\` in installed builds).
- Check **System Health** inside the desktop app to inspect subsystem probes (`Audio`, `DB`, `Live`), disk space, memory usage, and the crash folder path.

---

## 6. Windows SmartScreen Warning on `AURIX.exe` / `AURIX_Setup.exe`

- Open-source builds are **unsigned** (no commercial EV Authenticode certificate is embedded in this distribution). Windows Defender SmartScreen may show *"Windows protected your PC"* until signed or explicitly allowed via **More info -> Run anyway**, or built locally from source via `packaging/build_release.py`.
