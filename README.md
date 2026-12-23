# Meet Interview Assistant (Windows) — Google Meet → your ChatGPT conversation

A Windows 11 desktop app for English (en-US) software engineering interviews on Google Meet:

1. It reads **live Google Meet captions** from the Chrome window you already use (your normal,
   signed-in profile).
2. When you press **Ctrl+Enter**, it takes **everything said since your last send**.
3. It pastes that text into **your existing ChatGPT conversation** (chatgpt.com in your own
   Chrome, or the ChatGPT desktop app).

**No OpenAI API key and no API billing.** No Chrome extension, no new browser profile, no
passwords, no cookies. The app never types into the meeting, and never sends anything you did not
trigger. Auto-submit is **off** by default.

> Many companies have rules about AI help during interviews. Check what the employer allows.

---

## Quick start

Requirements: Windows 10/11 64-bit, Python 3.11+ (tested with 3.12), Google Chrome.

```bat
setup.bat
launch.bat
```

`launch.bat --test-mode` runs with simulated captions and fake answers in the floating window. It
never pastes into ChatGPT.

### Before each interview

1. **Turn on Chrome accessibility** so the app can read captions exactly (no OCR). Do one of:
   * **Each Chrome session:** open `chrome://accessibility` and switch on **Web accessibility**.
   * **Permanently:** close Chrome, then add `--force-renderer-accessibility` to your Chrome
     shortcut's *Target*. It is the same profile and the same sign-in; no security setting is
     changed.
2. **Open your ChatGPT conversation** (the one with your interview instructions) in its **own
   Chrome window**, not as a tab next to Meet. Switching tabs would hide the meeting from the app.
3. **Join the Meet** in Chrome and turn on captions (**CC**). Pick the caption language in Meet
   (English).
4. **Start the app** (`launch.bat`). The **dashboard** shows the meeting window, caption status (a
   green dot means caption text is arriving) and the ChatGPT window.
5. **First time only:** in the dashboard, click **Send interview setup to ChatGPT**. This pastes
   your answer style (stored locally, Settings → Interview info), resume and job description into the
   conversation.

   Already prepared a chat by hand (your prompt, resume and job description pasted earlier), or
   continuing the chat from an earlier interview round? Open that chat and skip this step; Ctrl+Enter
   works in any conversation and points ChatGPT back to the instructions given earlier in it.

### During the interview

* After the interviewer's question, press **Ctrl+Enter**.
* On the **first send** of a session the app asks you to confirm the ChatGPT conversation (window
  title and URL). After that, it only sends while that same conversation is open. An empty new chat
  works too: when ChatGPT gives it its own address after the first message, the app follows it.
* The question is pasted into ChatGPT. Press **Enter** there, or turn on **Auto-submit** in the
  dashboard.
* Read the answer in ChatGPT. *Keep the ChatGPT window on top* (Settings → ChatGPT) helps.

### Updating from the Japanese version

The app was first built for Japanese interviews. On the first start after updating, saved settings
are converted once: OCR language `ja-JP` becomes `en-US`, and the old Japanese default answer style
becomes the English one. An answer style you edited yourself is kept; change it in Settings →
Interview info. Furigana was removed. Japanese (CJK) captions are still parsed if a meeting uses
them. Send *Send interview setup to ChatGPT* again in a new chat so ChatGPT gets the English style.

---

## What Ctrl+Enter does

1. **Waits for Meet to show your last words.** Meet shows captions 0.5–2 s after speech. In real
   calls, a press right after speaking came before the last sentence was on screen. So the app
   always waits at least 1.5 s, then until captions have been still for 0.6 s, max 4 s. With Windows
   Live Captions: at least 1 s, still for 0.5 s, max 2.5 s.
2. **Takes everything said since your last send** (default). A bookmark remembers where the last
   message ended, so nothing is repeated and ChatGPT gets the whole interview. The bookmark moves
   only after a successful paste, and each ChatGPT conversation has its own: a new chat gets the
   whole interview so far. A message holds at most 9,000 characters (about 10 minutes of speech),
   because ChatGPT turns longer pastes into file attachments; if there is more, the oldest part is
   left out. During a very long explanation, press Ctrl+Enter now and then to send all of it.
   If only words like "okay", "great" or "got it" are new, nothing is sent; they go into the next
   message. If you press while someone is in the middle of a sentence and they go on within 3 s, the
   next message repeats that sentence from its start.

   Other modes:
   * *Last caption lines on screen* (Settings → Captions → *Ctrl+Enter sends*, 1–10 lines). These are the lines as Meet shows them, wrapped at
   the edge of the caption area, counted from the bottom; speaker-name rows are not counted. A
   short message makes ChatGPT reply much faster than sending every caption. Lines of one speaker
   are joined into one "Speaker: text" row. Chrome and Windows Live Captions both report where
   each line starts on screen, so the cut is exact. OCR doesn't, so its lines are estimated at
   about 80 English letters (40 CJK characters) wide; the same estimate is used for a moment
   if a line read fails while the text is moving. If Meet has already cleared its captions, the
   last captions the app saw are used.
   * *Last N caption sentences*.
   * *All captions shown on the Meet page* (newest 12,000 characters at most). Slower replies.
   * *Original captions of the last N seconds* (default 30 s, counted back from the last caption
     words, not the key press).
   * *Latest question* (`app/processing/question_extractor.py`): the last
   question-like sentence (ends in "?", or starts like "How do you…", "Tell me about…"), plus the
   previous sentence only when the question is very short, continues an unfinished sentence, or is
   still being spoken. It never adds words. Example: "Please introduce yourself. Okay, thank you.
   How many years have you worked as a full-stack engineer?" → "How many years have you worked as
   a full-stack engineer?"
3. **Skips accidental repeats** (`app/processing/duplicate_detector.py`). Presses closer than 2 s
   are ignored. If nothing new was said since the last send, nothing is sent; Ctrl+Shift+R sends
   the last message again. (In the other modes, press Ctrl+Enter again within 8 s to send the same
   text anyway.) Only one Ctrl+Enter is handled at a time.
4. **Optional preview:** with *Preview and edit the question before sending*, an editable dialog
   opens first.
5. **Pastes into ChatGPT**, only after checking that:
   * the selected window still shows the **confirmed conversation** (URL check);
   * ChatGPT is really the **foreground window** (checked before every keystroke);

   If the message box already has text, that text is kept: the captions are added after it and both
   are sent together. Only the app's own earlier paste is replaced, if it was reported as failed,
   because its captions are in the new message again.

   After pasting, it checks that the text arrived in the message box, then presses Enter (with
   auto-submit) and returns focus to Meet. Your previous clipboard text/image is restored.
6. **Records** the question in `Documents\MeetAIAssistant\captions\captions_<date>.txt`, including
   presses that found no captions, so every press leaves a trace.

### The message sent to ChatGPT

```text
New captions since my last message:
"""
Sarah: Thank you. Tell me about your experience. How many years have you worked as a full-stack engineer?
"""
If the interviewer is waiting for an answer from me, write it in the language of their question, following my interview instructions above. If they asked several questions together, answer all of them in order. If there is no question, reply only "Noted" and remember this as background.

```

The text around the captions is short on purpose. The full rules (how to read captions, tone, length,
formats) are in the setup message, so send **Send interview setup to ChatGPT** once in each new chat.

### Interviews in two languages (for example English, then Spanish)

ChatGPT answers in the language of the question, so the app needs no setting. **When the interview
changes language, change the caption language too** (Meet's caption settings, or Live Captions → ⚙ →
Language): captions listen for one language at a time. Keep Meet's own menus in English, because the
app finds the captions by their English label. Try the switch once before the interview.

### Reading ChatGPT's answer

The answer stays in the ChatGPT window. The app does **not** copy ChatGPT's replies into its own
window: OpenAI's terms forbid automatically extracting ChatGPT output, and the page structure is
not stable. This is the spec's dependable fallback. The app reads only the **message box** (your
own input), to check that it is empty and that the paste arrived.

The older OpenAI API mode (answers in a floating window, needs an API key) is no longer in the
Settings window; it can still be turned on with `"answer_target": "api"` in `settings.json`.

### Making ChatGPT reply fast

* **The app's part** takes about 2 s from Ctrl+Enter until the message is sent (about 1.5 s with
  Windows Live Captions). That's a 1.5 s (1 s) wait so the last spoken words are on screen, plus
  ~0.4 s to find the chat, paste and press Enter (measured on a long
  chat; before v7 the paste took ~2 s because the message box was searched three times).
* **Each message asks for the answer right away** in 3–5 short sentences, so ChatGPT finishes
  sooner. The default answer style says the same.
* **In ChatGPT, pick a fast model** (the "Instant" / non-thinking one in the model menu), not
  "Thinking" or "Auto". Thinking models can spend 10+ seconds before writing anything.
* **Start a new chat for each interview** and send the interview setup once. Very long chats
  answer more slowly.

---

## After the interview: the whole transcript

Click **End interview — save whole transcript** in the dashboard (or in the tray menu). The app
writes every caption of the interview to
`Documents\MeetAIAssistant\transcripts\interview_<date>_<time>.txt` and shows it:

```text
Interview transcript
Date: 2026-10-30   Time: 14:00 – 14:31   (31 min)
Meeting: Meet - abc-defg-hij - Google Chrome
Captions: Windows Accessibility (automatic speech recognition; may contain errors)
Speakers: Sarah, You
------------------------------------------------------------

[14:30:00] Sarah: Nice to meet you. Please introduce yourself.

[14:31:05] You: Hi, I'm Alex.
```

* Buttons: **Copy all**, **Open file**, **Open folder**, and **Start new interview**, which clears the
  captured captions; the saved file is kept.
* The transcript is also **autosaved every minute and when you quit**, so nothing is lost if you
  forget the button or the app closes.
* Only captions the app saw are included, so start the app before the interview. It is saved on
  this PC only and is **not** sent to ChatGPT. With Windows Live Captions there are no speaker
  names.

## Hotkeys (configurable)

| Hotkey | Action |
|---|---|
| **Ctrl+Enter** | Send everything new since the last send (to ChatGPT by default) |
| Ctrl+Shift+Enter | Send to ChatGPT, whatever Ctrl+Enter is set to |
| Ctrl+Shift+R | Send the last question again (no duplicate check) |
| Ctrl+Shift+C | Copy the answer shown in the floating window (OpenAI API mode) |
| Ctrl+Shift+H | Show/hide the floating window (OpenAI API mode; otherwise shows the dashboard) |
| Ctrl+Shift+P | Pause/resume caption monitoring |

Hotkeys use Win32 `RegisterHotKey`. Windows gives each key combination to one program, so
Ctrl+Enter never reaches Meet. Conflicts are reported. Only one copy of the app runs: starting it
again closes the running copy.

---

## Windows

* **Dashboard — the only window when answers go to ChatGPT (the default):** meeting window,
  capture method and status, OCR language check, **Select Caption Region**, Live Captions, ChatGPT
  window picker, confirmed conversation, **Auto-submit** and **Preview** toggles, latest recognized
  caption, the text sent, send status, errors and timings, **Send captions to ChatGPT now**,
  **Pause capture**, **End interview**. Closing it (X or Alt+F4) quits the
  app completely: the answer window and the tray icon close too, and the transcript is saved. To keep
  the app running out of the way, minimize it.
  It stays above other windows; untick **Keep on top** to change that. **Compact view** shows only
  what you need during the interview: caption status, latest caption, last text sent, send status,
  errors, and the send, pause and end buttons. The app always opens in the full view, so you can set
  up the next interview.
* **Floating answer window (OpenAI API mode only):** always on top, never takes keyboard focus.
  Draggable, resizable, adjustable opacity and font size, Copy and Hide buttons. It is not shown
  when answers go to ChatGPT, because the answer is in the ChatGPT window.
* **Settings:** only what the ChatGPT workflow needs, in four tabs: **Captions** (caption source,
  meeting window, number of lines, OCR language), **ChatGPT** (window, auto-submit, switch back,
  keep on top, confirm conversation, preview), **Interview info** (resume file, job description as a file or pasted text,
  company, tech stack, answer style) and **Hotkeys & files**. Tuning options (waits, timings,
  parser settings, appearance) keep their values in `settings.json`.

---

## Caption capture

### UI Automation (primary), tested on real calls

The app reads Meet's caption area (`aria-label="Captions"`) through Windows UI Automation. It
was tested on real Google Meet calls on this machine, with Japanese and English captions:

| Finding | Result |
|---|---|
| Caption area found | ~60 ms; each read ~1–2 ms |
| Real Meet structure (name part + text part per block) | parsed; speaker names kept |
| Meet's **Settings → Captions** tab (same name, with dropdowns) | detected and rejected |
| Caption-language badge ("@ English") | ignored |
| Chrome without a separate web-content child window | page found through the main window |

Requirements: Chrome web accessibility on (see Quick start), and Meet as the **active tab** of
its window. Other windows can cover it, and you can work in ChatGPT.

### OCR fallback

* **Select Caption Region** (dashboard): drag a rectangle over a snapshot of the Meet window. It
  is stored relative to the Meet window, so it stays valid when you switch to ChatGPT, move or
  resize Chrome, or change monitor/DPI.
* Windows OCR (`en-US` by default). The dashboard shows whether OCR for that language is installed.
* OCR only runs when the region's pixels change. Meet must be **on screen and not minimized**:
  OCR cannot read invisible content, and the app says so. In *auto* mode OCR is used only if
  Chrome does not expose the page **and** a region has been selected.

---

### Windows Live Captions (alternative source)

Instead of Meet's captions, the app can read **Windows 11 Live Captions** (Win + Ctrl + L). It
transcribes the PC's sound **on the device**, so it works with **any meeting app** (Meet, Zoom
desktop, Teams…) and needs no Chrome setting.

* Turn it on with the dashboard button **Start / use Windows Live Captions**, or set Settings →
  Captions → Caption source → *Windows Live Captions* and press Win + Ctrl + L.
* Set the language in Live Captions → ⚙ → Language: English (United States).
* **No speaker names.** Only the PC's sound is captioned, which is mostly the interviewer. Your
  microphone is included only if you turn on *Include microphone audio* in Live Captions.
* Ctrl+Enter works the same way: it sends the last 3 lines **as shown in the Live Captions
  window**. Live Captions scrolls older text away, so a small window may show fewer lines; then
  everything it shows is sent. The message to ChatGPT says the captions come from Windows Live
  Captions.

Verified on the development PC (Windows 11 23H2, Live Captions in Japanese, before the switch to
English): sentences spoken by a Windows text-to-speech voice were read from Live Captions in ~1–3 ms
per read, and the on-screen lines matched the window's line breaks. Not yet tested in a real call,
and not yet tested with English Live Captions.

## Chrome integration strategies

* **A — Windows UI Automation + keyboard (used).** Works with your normal, already-running Chrome
  and your existing sign-ins. The app finds ChatGPT by its address bar (`chatgpt.com/…`), checks
  the conversation URL, focuses the message box, verifies focus and pastes.
* **B — Chrome DevTools Protocol / Playwright (not used, by design).** It only works when Chrome
  is *started* with `--remote-debugging-port`. Adding the flag to a running Chrome does nothing.
  Since Chrome 136, remote debugging is **refused for the default user-data directory** (your
  normal profile), so CDP would require a separate profile and signing in again. The spec rules
  that out.

---

## Timings (measured, shown in the dashboard and logged)

Caption capture, OCR (when used), question extraction, window focus, paste (+ verify and
submit). ChatGPT's own reply time is server-side and outside the app's control.

---

## Files and privacy

* Settings: `%APPDATA%\MeetAIAssistant\settings.json` (example: `config/settings.example.json`).
* Log: `Documents\MeetAIAssistant\logs\assistant.log`. Timings and errors only; never caption
  text, questions or keys.
* Questions you sent: `Documents\MeetAIAssistant\captions\captions_<date>.txt` (can be turned off).
* Whole-interview transcripts: `Documents\MeetAIAssistant\transcripts\interview_<date>_<time>.txt`.
  Optional `transcript_<session>.txt` of the small caption buffer is **off** by default.
* Caption text leaves the PC only when you press Ctrl+Enter (or with auto-submit). No audio is
  recorded. No credentials or cookies are read or stored.

---

## Project layout

```text
main.py                     entry point; setup.bat / launch.bat / run_tests.bat / build_exe.bat at the root
app/controller.py           Ctrl+Enter flow: wait → extract → dedupe → review → confirm → paste
app/capture/                chrome_detector, accessibility_capture, ocr_capture, screen_capture,
                            caption_buffer (rolling buffer, merging), capture_worker
app/processing/             question_extractor, duplicate_detector
app/chatgpt/bridge.py       ChatGPT window, conversation check, message box, guarded paste
app/hotkeys/                RegisterHotKey thread
app/gui/                    main_window (dashboard), floating_window, settings_window,
                            region_selector, review_dialog
app/ai/                     optional OpenAI-API answers; prompts and setup message
app/utils/                  logging, timings, caption files, single instance
tests/                      pytest suite + Meet / Zoom / ChatGPT stand-in pages
scripts/                    uia_mock_test.py, chatgpt_mock_test.py (developer checks)
```

---

## Verification status

**Verified on this machine:**

* 193 automated tests pass (`run_tests.bat`; 2 of them run only on Windows). They cover
  caption merging, English text (and CJK text, which is still parsed), speaker handling, question extraction (including the spec example), duplicate detection, the
  Ctrl+Enter flow in the real controller, the ChatGPT safety checks, settings and the GUI.
* Real Google Meet calls: caption capture and question extraction (see the table above).
* Your real ChatGPT window found by URL while the chat had a custom title.
* A local ChatGPT stand-in page (`scripts\chatgpt_mock_test.py`) in real Chrome: a paste with
  auto-submit arrived exactly once (focus ~80 ms, paste + check ~170 ms), and a send into a
  message box that already had text sent both, with the text first.

**Not verified:**

* Focusing the message box on **real chatgpt.com**, and reading it to check that it is empty. The
  app looks for the box by its element id `prompt-textarea`, or by its class `ProseMirror` (the page
  dropped the id in December 2026). If both change, the app can still paste into wherever ChatGPT
  puts focus, but the empty-box and paste checks are skipped and the log says "message box was not found".
* The ChatGPT **desktop app** (only its window detection).
* The `chrome://accessibility` toggle (only the command-line flag was used in testing).
* Multi-monitor and DPI-change behaviour on real hardware (the region math is unit-tested).

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| "Chrome is not exposing page content" | Turn on Chrome accessibility (Quick start step 1). Keep Meet as the active tab. |
| "Caption area not found" | Turn on captions in Meet. For a non-English Meet UI, add the translated label to `caption_region_names` in `settings.json`. |
| Last sentence missing | Wait a moment and press again; the status line warns when words arrive after a send. The waits are `caption_min_wait_ms` / `caption_settle_ms` in `settings.json`; for Windows Live Captions `live_caption_min_wait_ms` / `live_caption_settle_ms` / `live_caption_max_wait_ms`. |
| "Same question as the last send — skipped" | Press Ctrl+Enter again within 8 s to send it anyway, or use Ctrl+Shift+R. |
| "Pasted, but ChatGPT has not sent it yet" | ChatGPT is probably still writing. Press Enter in ChatGPT when it is done; if you press Ctrl+Enter instead, the new captions are added and all of it is sent. |
| "different conversation" | Switch the ChatGPT window back to your interview chat, or click *Use the conversation open now* in the dashboard. |
| Hotkey "already used by another application" | Close the other program, or change the hotkey in Settings → Hotkeys & files. |

## Building the EXE

```bat
build_exe.bat
```

This runs the tests, then builds `dist\MeetAIAssistant\MeetAIAssistant.exe` (no console) and
`dist\MeetAIAssistant-win64.zip`. Quit the app before building, because a running copy locks the
files.
