# Manual UI checklist

Run through this list after every change to `web/`. One box per behaviour. A box is checked only if you saw it work.

## How to review

Repeat the pass over this matrix:

- **Widths:** 360 px, 900 px and 1280 px (narrow is below 860 px, medium from 860 px, wide from 1100 px).
- **Theme:** light and dark.
- **Companion:** with the avatar model (`characters/maya/avatar.vrm`) and without it.
- **Language:** the interface in English and in Spanish (Profile, "Interface language").
- **Server:** the real server (`uvicorn app.main:app --host ::1 --port 8000`, opened at http://coach.localhost:8000
  with the key link its console prints) for anything that needs voice or a real brain;
  the demo server (`python scripts/demo_server.py`, port 8001, fake models, no GPU, no Claude) for everything else.
  Maya Brooks and her bundled CC0 VRM (`characters/maya/avatar.vrm`) appear on the demo out of the box.

At every width: no horizontal page scroll, nothing cut off, every button reachable, touch targets of 44 px or more.

## Header and menu

- [ ] The header shows the app's name, the menu (Conversation, Interview, Lessons, Stories, Classes, Pronunciation), the connection status and the profile button (an icon).
- [ ] Wide: one row. Medium and narrow: the name, the status and the profile button on top and the menu on a row of its own.
- [ ] The menu never wraps: when it does not fit it slides sideways, the edges that hide items fade out, and the current item is scrolled into view.
- [ ] The current screen's item (or the profile button, on Profile) is filled; the other items are not.
- [ ] The profile button opens Profile; Profile is not in the menu.
- [ ] During a session the menu and the profile button are dimmed and take no clicks nor focus (wide and medium); narrow, the header is hidden and the session bar takes its place.
- [ ] Stories uses a wider column (two columns when wide); the other screens a centred column of at most 640 px.

## Start-up

- [ ] Wide: the companion's column on the left, as tall as the window, with the standing box over the bottom of her picture. Medium and narrow: her strip on top (lower during a session) with the standing box under it.
- [ ] The standing box shows the status line (streak, mood, relationship) and the days without practice.
- [ ] The affection bar is drawn under the status and is hidden when there is no affection value.
- [ ] The greeting is shown in a bubble in the standing box; with the avatar it is spoken aloud once, with the tone of its face.
- [ ] If the browser blocks audio, the greeting plays after the first click or key press while still on the home screen; starting a session silences it.
- [ ] `/api/health` warnings (e.g. no phoneme model) are shown to the user.
- [ ] Without the avatar model (or without WebGL) neither her column nor her strip appears, the content stays centred and nothing else breaks.
- [ ] With a broken YAML (`characters/maya/character.yaml`, `avatar.yaml`) the page still loads, the companion rests in neutral and without gestures.

## Interface language

- [ ] Profile has "Interface language": automatic (the browser's language) plus one option per locale file.
- [ ] Saving another language reloads the page in that language; saving the same one does not reload.
- [ ] Automatic picks the browser's language if it has a file, else English.
- [ ] Every text the browser writes and every server message (errors, YAML labels, terminal launcher, and the Coach's explanations) switches cleanly between English and Spanish (default `en` when unset, or matching browser `Accept-Language`, overridden by saved `profile.language`).

## Session screen

- [ ] Wide: the companion on the left, the chat in the middle and the feedback column on the right. Medium: her strip on top, the chat and the feedback column under it. Narrow: one column with the chat and the microphone; the feedback goes in the sheet.
- [ ] Wide and medium: the feedback column collapses sideways to a narrow rail on the right (giving its width to the chat and class), and opens back automatically if a report, result or "Practice your words" arrives.
- [ ] The session bar shows the mode and what it is about (the topic, the lesson or the story), the progress where there is one, and End. Narrow, also the status and a back arrow that does what End does.
- [ ] The talk bar: the round microphone in the middle with Retry and Replay audio as icon buttons at its sides; wide and medium, "Press and hold (or the space bar)" under them.
- [ ] Bubbles: the companion's on the card's tone, the learner's on the accent, each with its straight corner towards who speaks; doubtful words and pronunciation marks still show.

## Talking

- [ ] Holding the microphone records: it grows and turns red, with a counter and "Release to send · slide ← to cancel" above it.
- [ ] Releasing sends the turn; the transcript appears with doubtful words underlined.
- [ ] Sliding left (about 80 px) while holding shows "Release to cancel"; releasing there drops the recording: nothing is sent nor counted. Sliding back sends again.
- [ ] Leaving the button while holding keeps the recording; releasing anywhere sends it.
- [ ] The space bar holds to talk ("Release to send · Esc to cancel"); Escape drops the recording.
- [ ] A recording over 300 s is cut by the UI and sent; the server error for a longer one is shown.

## Conversation

- [ ] Start a conversation with a topic: the session opens and the companion greets.
- [ ] The reply text appears and its audio plays; the companion's mouth follows it; the face of the reply starts with the voice.
- [ ] The feedback card of the turn appears with corrections, pronunciation issues and scores.
- [ ] A turn with no speech shows the "no speech" message and does not count.
- [ ] "Replay audio" replays the last reply.
- [ ] The states idle, listening, thinking and speaking are visible on the companion.
- [ ] A kiss in the reply uses its face and is spoken as a kiss, not spelled out.
- [ ] End closes the session and shows "Practice your words" before the session ends; "Back to start" returns to the home screen.

## Interview

- [ ] The selector offers the interviewers and the interview types from `interview.yaml`; the number of questions is 3 to 8.
- [ ] Progress (`answered/total`) advances after each answer.
- [ ] Immersion off: the feedback card shows after each answer.
- [ ] Immersion on: the immersion note shows, the feedback cards are hidden (narrow: no tags) and "Correct what I said" is not offered; at the end every card (narrow: every tag) appears, with the pronunciation marks.
- [ ] Asking to repeat the question makes the interviewer repeat it; progress does not advance and the answer is left out of the report.
- [ ] Asking to repeat the last question does not close the session; the next real answer closes it.
- [ ] Retry re-answers the same question without consuming one.
- [ ] After the last answer the interviewer wraps up, a "report pending" state shows, then the report.
- [ ] The report shows scores, strengths, improvements, per-question verdicts and model answers, native phrases and next steps.
- [ ] With approved stories in the bank, each question of the report shows its story, the better story and the warnings.
- [ ] End pressed early still produces a report with what was answered.

## Lesson

- [ ] The lesson list shows each lesson on its card with its objective, how often it was practiced and its last score.
- [ ] Starting a lesson shows a pending state while the card is prepared, then the card (explanation, steps, key phrases, example).
- [ ] The example plays its audio and the companion's mouth follows it.
- [ ] If the card fails, an error is shown and no session starts.
- [ ] The practice follows the interview flow: progress, repeat, retry.
- [ ] The final result (score from 1 to 5, summary, tip) appears after the last answer or after End.

## Story round

- [ ] Practicing an approved story opens the session screen with the story's help.
- [ ] Level 1-7 (`full`): key points, the English version and the terms are visible.
- [ ] Level 8-14 (`cues`): only the cue words are visible; the rest is behind "Show the key points".
- [ ] Level 15+ (`none`): only the "Show the key points" button is visible.
- [ ] Opening "Show the key points" sends `help_opened` once, however many times it is opened; with `full` help nothing is sent.
- [ ] Feedback shows warnings (blame, private name, AI over-claim) with the quote and a suggestion.
- [ ] The result shows score, summary, structure (situation, role, action, result, next), warnings and a tip, plus the level change.
- [ ] If the story was deleted during the round, an error is shown and the result is empty.

## Narrow session (below 860 px)

- [ ] Under each learner bubble, a tag: "Analyzing…" until the feedback arrives, then its summary ("1 correction · 1 sound", "No corrections" or "Feedback not available").
- [ ] Tapping a tag opens the sheet with that turn's card alone, "Correct what I said" and the audio buttons included; while it is open nothing can be recorded.
- [ ] The sheet closes with Escape, a tap on the dimmed page, its close button or a drag down of its top bar; the focus goes back to the tag.
- [ ] The story's help and the lesson's card go in a panel that folds, under the session bar: open with the lesson's card and with `full` and `cues` help, folded with `none`. It never covers the microphone: in a short window it shrinks and scrolls instead.
- [ ] Once the report, a result or "Practice your words" arrives, the session bar shows "Summary · Chat" and the summary view takes the chat's place; "Chat" goes back to the conversation and its tags.
- [ ] Crossing 860 px (resizing the window) moves the same boxes, without losing anything: going wide closes the sheet and every card is back in the column; going narrow again, every bubble still has its tag.

## Correct what I said

- [ ] The "Correct what I said" button is on the feedback card of the last turn only, and not on earlier turns.
- [ ] The editor shows the transcriber's words (each plays the user's voice), the full text and the list of changes.
- [ ] "Your voice" and "How to say it" play audio and do not move the companion's mouth.
- [ ] Sending a text with no real change (only case or punctuation) shows the rejection error.
- [ ] Sending an empty text, or one over 8000 characters, shows the rejection error.
- [ ] After sending, speak, retry and a second correction are disabled; they come back as in a normal turn.
- [ ] The companion answers again and the new reply replaces the old bubble.
- [ ] If the companion fails to answer again, the old reply stays and an error is shown; the turn is still correctable.
- [ ] The card is rebuilt with the verdict of each change on top and "(corrected)" next to the quote.
- [ ] In an interview, a correction on the last answer is not offered; a correction that makes an answer the last one closes the session.
- [ ] A correction of a retry only redoes the analysis (the companion does not answer again).

## Practice your words

- [ ] It appears after every mode, with up to 5 words, before the session ends (wide and medium: in the feedback column, with the report or result and above the turns' cards; narrow: in the summary view).
- [ ] Each word shows its level, what was said and what was expected, and plays "How to say it".
- [ ] A practice sentence loads with its audio; the companion's mouth follows it.
- [ ] "Another sentence" fetches the next sentence.
- [ ] Recording is one click to start and one to stop (or Enter or space on the button); the button turns red while it records.
- [ ] While recording, the model button, another sentence, the buttons that open another practice or remove a word, and all other audio are disabled.
- [ ] Leaving the tab or screen cancels the recording without scoring it, also while waiting for the microphone permission.
- [ ] The result shows ok, fail or unclear, the level change, the daily cap message when it applies, and the companion's line as a speech bubble (spoken).
- [ ] "I said it right" after a fail undoes the fail and counts as a success.
- [ ] A recording over 30 s is cut by the UI.
- [ ] In the interview, lesson and story modes the companion's reaction is professional (neutral face).

## Pronunciation tab

- [ ] The history lists words, pending first, each on its card with level, display spelling, its level bar and sounds.
- [ ] "Your sounds" lists the categories with their counts and status; a table too wide scrolls inside its card, never the page.
- [ ] Train opens the training card (the word's row is outlined): the explanation of its sounds, "Hear the difference" (the word and what it sounded like) and a practice sentence.
- [ ] "Next pending" trains the first pending word that is not being trained already.
- [ ] Remove deletes the word and its attempts.
- [ ] "I said it right" from the list removes the word.
- [ ] A mastered word (level 20) is shown as mastered.
- [ ] A broken catalogue shows an error with the reason instead of an empty list.

## Stories tab

- [ ] Wide: projects on the left and the bank on the right; below 1100 px the bank under the projects; both usable at 360 px.
- [ ] Create, edit and delete a project; the name, stack, how it was built, contribution and private names are saved.
- [ ] Add a source of each kind (GitHub, folder, written summary); a wrong repo or a relative folder shows its error.
- [ ] "Read sources" shows a busy state, then the proposed facts; a second click during the read is refused (409 shown).
- [ ] Approve, edit and delete a fact; add a manual fact.
- [ ] Create a story: choose category and project, write the telling.
- [ ] Questions are asked and answered; the draft appears in review with everything the interviewers will see, including the interviewer summary.
- [ ] "I didn't do this" marks texts and redoes the draft; the story goes back to review.
- [ ] Hand edits keep the status and level; a private name in an edit shows the 422 error.
- [ ] Approve puts the story in the bank with level 1; the categories show which are covered.
- [ ] Delete a story; "Practice" opens the round.
- [ ] A Claude failure (502) shows its reason and keeps the answers already written.

## Classes tab

- [ ] One card per technology of `technologies.yaml`; a broken file shows its reason and the rest of the app works.
- [ ] "Start" opens the starting point: what you already know (a text) or "I know nothing about this technology", which disables the text; "Continue" with neither shows the error, "Cancel" closes the form.
- [ ] "Continue" creates the course and launches its next step by itself, once: the starting questions or, with "I know nothing", the route, with its busy text in the card. If it fails, the reason and "Retry".
- [ ] A course left in its first step (a reload during the call or after a failure) launches nothing when the tab opens: it shows "Continue" and "Delete the course".
- [ ] The questions are answered in writing (a blank answer is allowed); "Propose my route" shows the busy text and then the route.
- [ ] The route shows "<technology> · your route" with "x of y passed"; each class has its number, title, kind, why and the links to its official pages.
- [ ] A link to an official page opens in a new tab, has a visible focus ring and wraps instead of pushing the page sideways.
- [ ] ▲▼ reorder the classes (▲ disabled on the first, ▼ on the last); each says its class in its tooltip and to a screen reader.
- [ ] "Remove" (on pending classes, failed ones and those asking for a package) asks first and takes the class out of the route.
- [ ] Each class shows its state under its title: nothing while pending; "Preparing… <step>" while it is prepared; "Asks for a package: <name>" with the package's link (new tab), what it is for, its documentation if it has one, "Approve and install <name>" and "Don't use <name>"; "Ready · <folder>" (also a passed class, prefixed with `✓` and showing its `X/5` score tag when evaluated) with "Open the class", "Open in VS Code", "Open the terminal", "Stop the environment" and how to use them; "Preparation failed: <reason>" in red, with "Prepare again"; while evaluating, "Evaluating… <step>" (or "Evaluation failed: <reason>" in red on error).
- [ ] Passed and evaluated classes in the route show collapsible "Last evaluation" (score, checks summary, strengths, improvements, optional technique note, and only `https` reference links) and, only when passed (`4/5` or `5/5`), collapsible "Reference solution" displaying starter/solution code blocks without `innerHTML`; failing or unevaluated classes never expose "Reference solution".
- [ ] "Command log" on an evaluated class includes the Reviewer commands (`reviewer`) alongside `preparer` / `app` commands.
- [ ] "Prepare", "Prepare again", "Open the class", "Open in VS Code", "Open the terminal" and "Stop the environment" say their class to a screen reader ("Prepare “…”").
- [ ] "Stop the environment" stops the class's containers (its terminal, its app and its services) and the card says "The environment of the class is stopped."; with Docker stopped it shows the reason. The class's dependencies are kept: the next "Open the terminal" or "Start your app" needs no new install.
- [ ] When Docker does not answer, a red warning under the screen's note says why, and no class can be prepared; everything else works.
- [ ] "Prepare" is disabled on every class while any class of the app is being prepared, also one of another technology.
- [ ] Every class but a pending one has its "Command log": opening it lists each command with ✓, ✗, ⏱ (cut off) or ✗ (refused), the command and its seconds ("No commands yet." without any); it stays open when the card is repainted.
- [ ] While a class is being prepared its step (and its open log) updates every 3 s without repainting: what you are typing in the card (e.g. "+ Ask for a class about…") and the focus stay; when the preparation ends, the screen reloads and "Prepare" comes back. Nothing is asked while another screen is shown.
- [ ] After any action of a card (▲▼, Prepare, Approve, Remove, Ask…), the focus stays in that card: on the same control, else on another control of the same class, else on the card's title; never back at the top of the page.
- [ ] "+ Ask for a class about…" with "Ask" adds the class at the end, or shows what is missing and keeps what you wrote.
- [ ] "Propose another route" asks first and replaces the classes; it is only there while every class is still pending.
- [ ] "Delete the course" asks first and brings back "Start"; it is there in every state with a course.
- [ ] One request at a time per card: while one runs, the card's buttons are disabled.
- [ ] AWS card (`aws`): "Open the terminal" on a prepared AWS class ensures the local `aws-emulator` image exists (rebuilding cleanly if removed from Docker Desktop), starts `aws` + `app`, and scripts/tests inside the terminal reach `https://127.0.0.1:9297` via `@aws-sdk/*` with verified TLS and zero warnings. (real server)

## Class with the companion

`scripts/browser-checks/class-session-check.mjs` covers the demo's part of this list. The voice, a real brain and the app's
environment need the real server with Docker Desktop running (marked "real server").

- [ ] "Open the class" opens the session screen: the session bar says "Class · <title>", the companion greets you as the instructor (professional faces), and the class panel shows the class's title, "Section n of N", "Previous" and "Next", the section (its title, its explanation with its code blocks, "Try it:" when it has one and its sources as links that open in a new tab) and, at the bottom, "Listen", "Open in VS Code" and "Open the terminal".
- [ ] Wide and medium: the panel sits right above the chat; its body scrolls inside it (at most 45 % of the window). In a short window (900×600, 1366×650, 1280×800) only the body shrinks, down to 96 px: the title, "Previous" and "Next", "Your app" and "Listen" and "Open in VS Code" always show whole, nothing is ever drawn over the chat and the chat keeps at least 128 px. When all that does not fit, only the middle of the chat column (the panel and the chat) scrolls: the session bar, the microphone and the typed-doubt box always stay in view.
- [ ] Wide and medium: the class panel can be collapsed vertically from its header (giving the chat the whole height), and the "Questions" section can be collapsed vertically (expanding the class body to fill the reading height).
- [ ] "Ask" keeps its label on one line at every width.
- [ ] Narrow: the panel is in the folding panel under the session bar ("The class"), open at the start; it never covers the microphone.
- [ ] A code block keeps its lines and scrolls sideways on its own; the page never scrolls sideways, also at 360 px. Text of the class that looks like HTML (`<script>`) shows as text, and only https addresses are links.
- [ ] "Previous" is disabled on section 1 and "Next" on the activity; when the one you pressed turns off, the focus moves to the other one (never to the page). "Next" after the last section shows the activity (its brief and its requirements), and she reads its brief by herself.
- [ ] Ending and opening the class again opens it at the section where you left it.
- [ ] "Listen" reads the section with her voice and her lips, part by part (its introduction, then each paragraph), shows the spoken part's text as subtitles below the button while she reads (and clears it when she stops), and turns into "Stop listening"; pressing it again stops her. (real server)
- [ ] The reading stops, and a part still on its way never plays, when you start talking (holding the microphone or the space bar), send a typed doubt, change section, her reply arrives or you press "End". While you are recording, "Listen" does nothing.
- [ ] A spoken doubt is a normal turn: your transcript, her reply and the English feedback card, with "Correct what I said"; the Coach never marks a technical term (a NestJS word, an API or code name) as an English mistake. (real server)
- [ ] Typed doubts: the box under the microphone, only in a class. Enter sends and Shift+Enter adds a line; while it is empty, "Ask" is disabled. Sending shows your bubble (without a feedback tag), stops her reading and disables "Ask" and the microphone until she answers; it has no transcript, no feedback card and no "Correct what I said". While a correction is on its way, "Ask" stays disabled until the corrected feedback arrives.
- [ ] The typed-doubt box takes at most 2000 characters: pasting a longer text keeps its first 2000 in the box.
- [ ] After a typed doubt, the spoken doubt before it can no longer be corrected: its card loses "Correct what I said", and if its feedback arrives after the typed doubt, it comes without the button. Your next spoken doubt has it again.
- [ ] Her replies show code blocks, lists and links as formatted text, never as HTML; her voice skips the code, and a reply that is only code plays no audio but frees the microphone and turns "Replay audio" off (it never plays her earlier answer). "Correct what I said" on a spoken doubt replaces her reply with the new one, also formatted. A heading like "Learn C#" keeps its "#".
- [ ] In the activity she gives hints and asks questions; she never writes the solution, even if you insist. (real server)
- [ ] "Your app" (a technology with `commands.dev`, like NestJS) is one row (it wraps when the panel is narrow): "Your app is stopped.", "Start your app", "Stop the environment" and "Your app's output", which opens the output under the row and closes it again (a screen reader hears it expanded or collapsed); closed at first.
- [ ] Wide and medium: the chat follows the newest line. After your typed doubt, her reply shows whole (also one with code), with the microphone and the typed-doubt box still in view; the panel may scroll up out of view, and "Previous" or "Next" brings it back to its title. The class opens at the panel's title: her greeting does not move it.
- [ ] "Start your app" starts it: "Your app is running at http://localhost:3100" (a link that opens in a new tab), the button turns into "Stop your app", and the output shows its last lines, asked for every 2 s while the session is open and the app runs. Editing a file in VS Code shows the reload in the output, and the page at localhost:3100 changes. (real server)
- [ ] Opening the class again while its app still runs shows "Your app is running at …" and keeps asking for its output every 2 s. (real server)
- [ ] Opening a class with Docker stopped (or with its environment files gone): "Your app is stopped." with the reason under it, in grey; nothing red until you press a button. A running app whose state can no longer be asked for shows the reason in red, and it goes when the app answers again.
- [ ] Starting the app of a class first stops the app of any other class. A port held by another program shows the port and what to do; Docker stopped shows its reason; a class whose environment files are gone shows their path. While a button works it keeps the focus, and a second press does nothing.
- [ ] "Stop your app" stops it (its output keeps its last lines); "Stop the environment" stops the whole environment (the terminal, the app and the services). Afterwards Docker Desktop's Volumes list has no new unnamed volume from the class's database; the class's `…-deps` volume is still there. (real server)
- [ ] The class's terminal (from Classes) says the app starts from the class ("Start your app button" in English, "boton Arrancar tu app" in Spanish); typing `npm run start:dev` there starts it, but it cannot be seen from Windows.
- [ ] A class prepared before the class panel existed (its compose published the port in the terminal's container): "Start your app" and "Open the terminal" rewrite its compose first, and its app starts. If that class's terminal is open, rewriting the compose closes it (its container is recreated without the port): open it again from Classes.
- [ ] "End" ends the class: her voice and the polling of your app stop, and you are back at the start screen, or at "Practice your words" when there are words to practise.
- [ ] Clicking "Evaluate my code" starts the background evaluation, updates the live progress line every 2 s (`Evaluating… <step>`), disables repeating "Evaluate my code" while running, and shows the completed review (`X/5`, tests summary, strengths, improvements, and optional technique block).
- [ ] When an evaluation finishes (from `Evaluate my code` or live polling), the instructor speaks the verdict (`spoken_summary`) aloud and shows its text in subtitles without replaying old verdicts on revisit.
- [ ] If any official check fails, times out, or is missing, the score is capped at `3/5` ("Capped at 3 because not all checks passed."), the class stays `ready` (not `passed`), and "Show reference solution" remains absent (`403` from `/api/classes/{id}/solution` if requested).
- [ ] Reaching `4/5` or `5/5` marks the class `passed`, reveals "Show reference solution" / "Hide reference solution", and loads the reference solution on click; opening an already evaluated class quietly displays its saved review (and toggle if passed) without interrupting narration.
- [ ] With the focus on a button of the class panel (also in the folding panel), the space bar presses it instead of recording.
- [ ] An AWS class (`aws`, no `commands.dev`) hides the "Your app" row (`has_app = false`) and evaluates cleanly with the local AWS Emulator running in the background (`Evaluate my code` passes official tests + Reviewer and reveals unlocked reference solution at `4/5` or `5/5`). (real server)

## Profile

- [ ] Name, the three texts and the keywords are saved and reloaded; a field over its limit shows the error.
- [ ] "Suggest with AI" fills suggestions without saving; with the three texts empty it shows the error.
- [ ] AI engine: the selector lists the providers (`Antigravity (agy)`, `Claude`), shows each provider's availability (`available` / `not found`), and saves the chosen provider across reloads.
- [ ] Switching the AI engine applies to upcoming sessions and requests without interrupting an already open session; a failing or unavailable save shows the error and keeps the previous engine.
- [ ] Character: the selector lists built-in and local character packs (`characters/` and `data/characters/`) with description and avatar note; switching characters reloads the live 3D avatar, mood/bond, separated memories, and per-character voice settings immediately and persists across page reloads.
- [ ] Companion voice: the candidates play a sample; the voice, speed, pitch, timbre, expressiveness and pauses controls stay in their ranges and the sample reflects them.
- [ ] Saving the voice applies it at once; a voice that cannot load shows its error and keeps the previous one.
- [ ] The bond section shows mood, relationship (with the affection-based relationship text when it applies), conversations, streak and the affection bar.
- [ ] Memories are listed newest first, and each one can be deleted.
- [ ] With a broken `character.yaml` or `lines.yaml` (e.g. under `characters/maya/`) the section shows the error and the rest of the app works.

## Keyboard and accessibility

- [ ] Tab order follows the screen on every screen, and the focus ring (an accent outline) is visible on every control, also on a box that scrolls.
- [ ] Every icon button (profile, Retry, Replay audio, the back arrow, the sheet's close button) says its name in a tooltip and to a screen reader.
- [ ] The space bar records (hold) on the session screen when no control has the focus, also with the focus on the microphone or a turn's tag.
- [ ] With focus on a button of the feedback column, the sheet, the help panel, the class panel or the summary switch (including those of the feedback card and the correction editor), space presses the button instead of recording.
- [ ] With the sheet open the focus stays inside it, and the space bar never records.
- [ ] Enter on a practice record button starts and stops it.
- [ ] Text keeps a contrast of 4.5:1 or more in both themes.

## Disconnection

- [ ] Stopping the server during a session shows a clear connection-lost message.
- [ ] After a disconnection no report is generated and the UI returns to a usable state.
- [ ] Restarting the server and reloading works with no stale state.
- [ ] A conversation closed by disconnection still produces memories in the background (real server only).
