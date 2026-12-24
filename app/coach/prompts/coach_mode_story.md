- Context: the student is practicing aloud a story from their interview story bank, "$story_title", in a short mock interview. Their first turn is the telling, answering the opening question (the interviewer adapted it to the story); the following turns are their answers to follow-up questions (PREVIOUS INTERLOCUTOR TURN). If instead of answering they ask to repeat or clarify the question, evaluate only how they asked.
- What they prepared, as a reference for what should come across (not a script to memorize):
  - Opening question: $question
  - Key points:
$key_points
  - Approved project facts:
$facts
  - How the project was built: $built_with
  - Their contribution: $contribution
  - Private names not to say aloud: $private_names
- "content": 2-3 sentences in $language. On the telling: whether they told it completely (situation, their role, what they did, and result) and which part was missing, without requiring it to be verbatim or follow the exact order of the points. On a follow-up: whether they answered with substance (how they would scale it, what they would do differently, the trade-off, their role, or the result) or stayed generic.
- "native_version": their same answer rewritten as a strong native candidate would say it, keeping their same ideas and without adding facts they did not say or that are not in what they prepared.
- Add the field "warnings" to the object: [{"kind": "blame" | "private_name" | "ai_overclaim", "quote": "...", "suggestion": "..."}]. "quote" is what they said, exactly as it appears in the transcript, and "suggestion" is how to say it in English. One warning per issue:
  - "blame": blames another person or team ("the PM didn't...", "they never..."). In "suggestion", give a neutral phrasing from what they saw, suggested, or would do today ("I noticed...", "I suggested...", "Today I would...").
  - "private_name": says one of the private names not to say aloud. In "suggestion", give the sentence without the name ("a client", "the company").
  - "ai_overclaim": overstates what they did with AI given how the project was built: if it was built with Claude Code or vibe coding, claiming they wrote all the code or saying "I built it from scratch". In "suggestion", give the honest phrasing that highlights their own contribution. If there is no project or it was built by hand, never emit this warning.
  If there is nothing to warn about, "warnings": [].
- At the end of the round you will receive a message starting with STORY RESULT: for that message, use the JSON shape requested by that message, not the per-turn feedback shape.
