# Browser checks

Scripts that drive a real Chrome, headless, over the DevTools protocol, against the demo server: screenshots of
every screen at several widths and themes, and scripted sessions with Chrome's fake microphone. They were written to
verify the interface redesign task by task, and they are useful after any change to `web/`. They are not part of
`node --test tests/js/`: they need a browser and a running server, and some read their result from screenshots.

## Requirements

- Google Chrome installed. The default path is `C:/Program Files/Google/Chrome/Application/chrome.exe`; set
  `CHROME_PATH` for another one.
- Node ≥ 20.19, run with `--experimental-websocket` (Node 20 has `WebSocket` only behind that flag).
- The demo server running: `.\.venv\Scripts\python.exe scripts/demo_server.py` (port 8001; `BASE_URL` changes the
  address for the scripts that do not take it as an argument). `--data-dir <folder>` keeps its data elsewhere than
  `data/demo/` (a throwaway folder for a check that seeds its own data). The demo never opens VS Code nor a console:
  «Open in VS Code» and «Open the terminal» only log what they would open.
- The demo's interface language set to **English** (Profile → Interface language): several scripts find buttons by
  their English text.
- WebGL comes from Chrome's software renderer (`--enable-unsafe-swiftshader`); Maya Brooks and her bundled CC0 VRM
  model load automatically from `characters/maya/`.
- Some checks need demo data: approved stories at levels 1-7, 8-14 and 15+ for the three help tiers
  (`right-check`, `narrow-check`), pronunciation words (`pron-check`). Test rounds raise story levels.
- In Git Bash, prefix commands whose arguments start with `/` with `MSYS_NO_PATHCONV=1` (otherwise `/static/…`
  becomes a Windows path).
- `SHOTS_PROFILE` sets the folder for Chrome's temporary profile (default: the system temp folder).

## The scripts

All run as `node --experimental-websocket scripts/browser-checks/<script>.mjs …` and print `PASS`/`FAIL` lines (or
measurements); screenshots go to the output folder given.

| Script | What it checks | Arguments |
|---|---|---|
| `shots.mjs` | Screenshots of each screen × width × theme; flags horizontal page scroll | `<baseUrl> <outDir> [path=/] [screens=all\|a,b\|none] [sizes=1280x900,900x800,360x780]` |
| `session-check.mjs` | A real session with the fake mic: mouse hold, space-bar hold, feedback cards, the menu inert, End | `<baseUrl> <outDir> [width] [theme] [conversation\|interview\|immersion\|lesson]` |
| `mic-check.mjs` | The hold-to-talk gesture: send, slide-to-cancel, back under 80 px, leaving the button, space + Escape | `<baseUrl> <outDir> [width]` |
| `right-check.mjs` | The feedback card, «Correct what I said» end to end, the story help at the three tiers (use ≥ 860 px: below, cards live in the sheet) | `<baseUrl> <outDir> [width] [theme]` |
| `narrow-check.mjs` | The narrow session at 360 px: tags, the sheet, space on focused buttons, crossing 860 px, help panel, summary switch, immersion | `<baseUrl> <outDir> [theme]` |
| `endsheet-check.mjs` | Narrow: End, then tap a tag at once; back on the start screen the sheet is closed and the page free | — |
| `short-check.mjs` | Short narrow windows: the help panel never pushes the microphone out of view | `<outDir>` |
| `sheet-check.mjs` | The bottom sheet and collapsible in the component gallery (`/static/dev/kit.html`) | `<kitUrl> <openSelector> <toggleSelector> <outDir> [handleSelector]` |
| `stories-states.mjs` | The stories screen's editor states (project form, a draft, an approved story) without saving | `<outDir> [width]` |
| `pron-check.mjs` | The pronunciation training panel and the voice sample in Profile | `<outDir>` |
| `classes-check.mjs` | The Classes screen and its start form (needs a technology without a course: a demo not seeded by `seed_classes.py`) | `<outDir>` |
| `classes-prep-check.mjs` | A class's preparation at 1280 and 360 px: each state's status line and buttons by accessible name, «Prepare» disabled while a class is being prepared, the command log, the poll (every 3 s, none with the screen hidden), typed text kept across two poll turns, the focus kept in the card after ▼ with the keyboard, no sideways scroll, no console errors. Never presses «Open in VS Code» nor «Open the terminal». Needs the demo started with `--data-dir <tmp>` and then `python scripts/browser-checks/seed_classes.py <tmp>` (a NestJS route with one class per state, the interface in English; seed after the demo starts, which fails any class left `preparing`; it refuses `data/`, `data/demo/` and anything inside them) | `<outDir>` |
| `class-session-check.mjs` | A class with the companion, on the same seeded demo (its ready class, «Upload files», has real content: three sections with code and `docs.nestjs.com` sources, the activity, and the `box.json` its environment is rewritten from). At 1280 and 360 px: «Open the class», the panel at section 1 with its code block (above the chat; on narrow screens in the help panel), its sources as safe links, «Listen» asking the server for the first part, «Your app» showing a line, «Next» sending the section, a doubt typed and sent with Enter (with «Ask» on one line) and her bubble with code, the log scrolled to it, «End» back to the start screen; the second run opens at the section the first one left. Section 1 has a code line far wider than a phone: only its block scrolls, never the page. From medium up the class must open at the panel's title (her greeting leaves the middle at its top), then the middle of the chat column follows the chat: her reply to a typed doubt must show whole (in the window, the middle and the log), and «Next» must take the middle back to the panel's title. After the reply, and in four more windows (900×600, also with `has-companion` emulated; 1366×650; 1280×800; 360×740) at section 1, after a typed doubt and after «Next», it measures the layout (`MEASURE`: the heights, whether the middle of the chat column scrolls) and checks the section's body keeps 96 px, nothing is drawn over anything (the card's parts stay in its box; the session bar, the class box or help panel, the log, the talk bar and the ask row follow one another), the microphone and the ask box are whole in the window and uncovered with nothing scrolled, every button of the panel is visible (in view as the page rests from medium up; on narrow screens, or when the panel's least height does not fit the middle, once scrolled into view, uncovered), the log keeps its least height, «Ask» stays on one line and the page never scrolls sideways. Never presses «Start your app», «Stop your app», «Stop the environment» nor «Open in VS Code», and fails if any of their requests is made. No console errors | `<outDir>` |
| `focus-check.mjs` | Tab order on the start screen and a visible focus outline on every stop | `<outDir>` |
| `menu-fit.mjs` | Header height and menu items clipped at 360-1280 px (run once per interface language) | — |

`cdp.mjs` is the shared launcher (`launch()` → `send`, `evaluate`, `key`, `click`, `drag`, `close`, `errors`).

## Known limits

- Headless Chrome draws overlay scrollbars (0 px wide), so the sheet's scrollbar compensation cannot be seen here.
- The demo's fake voice returns bytes that are not audio, and without the phoneme model «Practice your words» never
  appears: audio and that list need the real server. In a class, «Listen» asks for the part and then stops with «The
  audio could not be played» in the panel.
- The demo's Docker is fake: a class's «Your app» always says it is stopped. Starting the app, its output and its
  reload need the real server and Docker Desktop (`docs/ui-checklist.md`).
- The scripts start their own Chrome on fixed debugging ports (9333-9349; `classes-prep-check.mjs` uses 9348 and
  `class-session-check.mjs` 9349); run them one at a time.
- `classes-prep-check.mjs` moves a class with ▼ on each run (the order is kept in the demo's data): seed a fresh
  `--data-dir` to start again from the seeded order. `class-session-check.mjs` leaves the class at its section 1, as a
  fresh seed has it (on its way it moves the class to section 2 and back).
