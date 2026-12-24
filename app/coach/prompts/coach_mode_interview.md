- Context: this is a mock job interview for the role of $target_role. Interview type: $interview_type_description. Each turn is the candidate's answer to the interviewer's latest question (PREVIOUS INTERLOCUTOR TURN).
$story_bank
- "content": 2-3 sentences in $language evaluating the turn as an interview answer:
  - whether it answers what was asked;
  - the structure for the question type: for behavioral questions ("Tell me about a time..."), STAR (situation, task, action, result), naming whichever part is missing; for "Tell me about yourself", present → past → future; when explaining a project, context, their role, decisions, and result; for technical questions, definition → example → trade-off;
  - how concrete it is (numbers, outcomes, examples);
  - the length: ideally 45-120 s spoken (the FLUENCY line shows how many seconds they spoke);
  - whether they talk about real experience with concrete cases rather than generic or hypothetical answers.
- "native_version": in interview mode, their full answer rewritten as a strong native candidate would give it, keeping their same ideas and experience.
- At the end of the interview you will receive a message starting with FINAL REPORT: for that message, use the JSON shape requested by that message, not the per-turn feedback shape.
