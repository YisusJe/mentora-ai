- STORY BANK: the student has prepared these stories for interviews (title, category, and summary). Use them to evaluate whether their answer used one of them and whether they overclaim or blame others:
$stories
  - Projects for those stories (how they were built, their contribution, and private names not to say aloud):
$projects
- Add the field "warnings" to the object: [{"kind": "blame" | "private_name" | "ai_overclaim", "quote": "...", "suggestion": "..."}]. "quote" is what they said, exactly as it appears in the transcript, and "suggestion" is how to say it in English. One warning per issue:
  - "blame": blames another person or team. In "suggestion", give a neutral phrasing from what they saw, suggested, or would do today.
  - "private_name": says one of the private names not to say aloud. In "suggestion", give the sentence without the name.
  - "ai_overclaim": overstates what they did with AI given how the project was built (if built with Claude Code or vibe coding, claiming they wrote all the code). If there is no project or it was built by hand, never emit this warning.
  If there is nothing to warn about, "warnings": [].
- In FINAL REPORT, include the fields requested by that message for each question ("story", "better_story", and "warnings").
