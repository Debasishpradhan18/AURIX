# AURIX — Windows Desktop Voice Agent (M0–M2 MVP)

**AURIX** (*Advanced Unified Reasoning & Intelligent eXecution*) is a voice-first Windows desktop agent built in Python around the Gemini Live API (`google-genai`), `sounddevice`, real-time audio DSP (`numpy`, `webrtcvad-wheels`), and an independent local policy/verification layer.

> **Current Stage:** M0–M2 MVP (stabilized echo-safe voice session + 3 bounded, allowlisted local tools).  
> **Scope Note:** Advanced UI, browser automation, screen vision, persistent memory, and workflow learning are intentionally deferred until M1/M2 acceptance tests pass on real hardware.

---

## Project Structure

```text
AURIX/
  AGENTS.md                        # Workspace engineering rules
  AURIX_PROJECT_REPORT.md          # Project requirements & technical specification
  main.py                          # CLI entry point (voice + text fallback + device/duplex flags)
  requirements.txt                 # google-genai, sounddevice, python-dotenv, numpy, webrtcvad-wheels
  .env.example                     # Local environment placeholder template
  .gitignore                       # Excludes .venv, .env, workspace/, __pycache__
  aurix/
    __init__.py
    config.py                      # Environment configuration & safe validation
    security.py                    # Allowlists, path canonicalization, junction/reserved-name checks
    actions.py                     # Bounded tool handlers (open_app, get_local_time, create_note)
    controller.py                  # Task lifecycle state, timeouts, idempotency, local cancellation
    dsp.py                         # 24->16 kHz speaker reference, NLMS AEC, noise suppression, WebRTC VAD
    audio.py                       # 16 kHz/24 kHz PCM I/O, device selection, AudioState, duplex gating
    live.py                        # Gemini Live adapter, echo-safe streaming, barge-in, tool dispatch
  tests/
    test_actions.py                # Offline tests for tools and workspace boundary enforcement
    test_controller.py             # Offline tests for policy, idempotency, timeouts, cancellation
    test_live_and_audio.py         # Offline tests for audio bounds, mute privacy, Live dispatch
    test_audio_echo_and_vad.py     # Regression tests for AEC, double-talk, VAD, NS, devices, duplexing
```

---

## Setup (Windows PowerShell)

1. Create a virtual environment and install dependencies (tested on Python 3.14.3; target specification is Python 3.11/3.12):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

2. Create your local `.env` file from `.env.example` (never commit `.env` or share keys):

```powershell
Copy-Item .env.example .env
# Edit .env locally to set your GEMINI_API_KEY and optional audio device / duplex settings
```

3. List your Windows microphone and speaker devices and verify configuration:

```powershell
.\.venv\Scripts\python.exe main.py --list-devices
.\.venv\Scripts\python.exe main.py --check
```

---

## Audio Modes, Echo Cancellation & Interruption Behavior

AURIX supports three configurable duplex modes via `AURIX_DUPLEX_MODE` (or `--duplex`):

1. **`half_duplex` (default — recommended for laptop speakers):**
   * Temporarily pauses microphone transmission while AURIX's speaker buffer is playing (plus a configurable `AURIX_SPEECH_HOLD_MS=350` acoustic tail holdover), sending `audio_stream_end=True` cleanly when playback begins.
   * Prevents AURIX from hearing its own voice and interrupting itself on open speakers or Bluetooth headsets with variable latency.
   * **Limitation:** Because the microphone is paused while AURIX speaks, **spoken barge-in is disabled during playback** in `half_duplex` mode; use `/stop` in the terminal (or switch to `full_duplex` / `auto` with headphones) to interrupt mid-sentence.
2. **`auto`:**
   * Runs the `AudioProcessorPipeline` (24→16 kHz far-end playback reference, cross-correlation delay alignment + NLMS adaptive echo cancellation with double-talk detection, spectral noise suppression, and WebRTC VAD).
   * Automatically engages half-duplex gating during playback when AEC has not yet converged or Echo Return Loss Enhancement (ERLE) is below 6 dB, and allows full-duplex spoken barge-in once AEC is reliably cancelling echo.
3. **`full_duplex`:**
   * Continuously runs AEC + noise suppression + WebRTC VAD during playback.
   * Suppresses pure echo/silence frames while speaking and triggers local `INTERRUPTED` playback cancellation when sustained near-end user speech (double-talk) is detected.

**Audio States:** `IDLE`, `LISTENING`, `THINKING`, `SPEAKING`, `INTERRUPTED`, and `MUTED`.

---

## Usage

### Voice + Text Hybrid Mode
```powershell
# Default half-duplex mode (recommended on speakers)
.\.venv\Scripts\python.exe main.py

# Select specific mic/speaker by name substring or index, and enable auto/full-duplex AEC
.\.venv\Scripts\python.exe main.py --input-device "Microphone Array" --output-device "Speakers" --duplex auto
```

### Text-Only Fallback Mode (no microphone/speaker required)
```powershell
.\.venv\Scripts\python.exe main.py --text-only
```

### Local Controls While Running
Type these commands in the console at any time (even if offline):
* `/mute` — Mute microphone locally (no audio chunks are sent to the cloud)
* `/unmute` — Unmute microphone
* `/stop` — Emergency stop: immediately clears buffered speaker audio and cancels pending/active actions
* `/status` — Show current audio state, task state, duplex mode, AEC ERLE, and action history count
* `/quit` (or `Ctrl+C`) — Cleanly close audio devices and exit

### Supported MVP Tools
1. **`open_app`** — Launches allowlisted Windows apps (`notepad`, `calculator`/`calc`, `explorer`/`file explorer`) without shell execution. Reports `"unverified"` launch attempt unless a window verifier confirms window presence.
2. **`get_local_time`** — Returns verified local system time, date, and timezone.
3. **`create_note`** — Writes a UTF-8 `.txt` note inside `workspace/`, refuses duplicates/overwrites, rejects reserved Windows names and path/junction escapes, and reads back the file to verify content.

---

## Privacy & Security Boundaries
* Detected speech audio is streamed to the Google Gemini Live API **only while unmuted** (and not gated by half-duplex playback). Standard API usage/charges apply.
* Raw audio and conversation transcripts are **not** saved to disk.
* API keys are never logged or printed (redacted in error messages).
* Model tool calls are treated as untrusted and validated independently in `aurix/security.py`.

---

## Testing & Verification Status

Run all offline unit and regression tests:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

### Current Verification Coverage
* **Offline unit & regression tests (mocked cloud, mocked audio streams, synthetic room echo/speech signals):** Covered by `tests/test_actions.py`, `tests/test_controller.py`, `tests/test_live_and_audio.py`, and `tests/test_audio_echo_and_vad.py`.
* **Manual tests NOT RUN in automated environment:** Live Gemini Live API voice conversation over real Windows microphone/speaker hardware, acoustic room AEC convergence with physical laptop speakers/Bluetooth headsets, and end-to-end latency targets.
