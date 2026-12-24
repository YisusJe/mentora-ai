import json

import pytest

from app.coach.report import AnsweredQuestion
from app.coach.stories import (
    BUILT_WITH, FACT_MAX_CHARS, FACTS_PER_READ, FIX_STORY_RESULT_MESSAGE, INTERVIEW_QUESTIONS_MAX, KEY_POINTS_MAX,
    QUESTIONS_MAX, STORY_CATEGORIES, STORY_RESULT_HEADER, STORY_RESULT_TIMEOUT_S, PrivateNameError, StoryDraft,
    StoryParseError, build_story_result_message, built_with_label, follow_ups_for, format_clarifications,
    format_project_for_story, help_tier, mentions_private, parse_facts, parse_story_draft, parse_story_questions,
    parse_story_result, story_category_label, validate_draft,
)
from app.store.db import Clarification, Fact, Project
from tests.helpers import VALID_STORY_DRAFT, VALID_STORY_RESULT


def facts_json(*facts: str) -> str:
    return json.dumps({"facts": list(facts)})


def test_parse_facts_drops_private_names_duplicates_and_long_ones():
    raw = facts_json(
        "  El catálogo   se guarda en local.  ",
        "El catálogo se guarda en LOCAL.",
        "La app corre en un contenedor Docker",
        "Acme paga las facturas.",
        "La app genera reportes por lotes.",
        "x" * (FACT_MAX_CHARS + 1),
        "   ",
        "Funciona sin internet.",
    )
    assert parse_facts(raw, known=["la app CORRE en un contenedor docker"], private_names=["acme"]) == (
        "El catálogo se guarda en local.", "La app genera reportes por lotes.", "Funciona sin internet.")


def test_parse_facts_caps_at_15_and_rejects_bad_json():
    many = facts_json(*[f"Hecho número {i}" for i in range(30)])
    assert len(parse_facts(many)) == FACTS_PER_READ
    for bad in ("no es json", '{"hechos": []}', '{"facts": "uno"}', '{"facts": [1]}'):
        with pytest.raises(StoryParseError):
            parse_facts(bad)


def test_mentions_private_is_case_insensitive_and_ignores_blank_names():
    assert mentions_private("Trabajé en ACME Corp", ["acme"])
    assert not mentions_private("Trabajé en una empresa", ["acme", "", "  "])
    assert not mentions_private("texto", [])


def test_mentions_private_matches_whole_words_only():
    # A short name must not match inside another word: "Ana" in manager, "Sol" in solved, "Max" in maximum.
    assert not mentions_private("I told the manager the analytics looked fine.", ["Ana"])
    assert not mentions_private("I solved it at maximum speed.", ["Sol", "Max"])
    assert mentions_private("Ana said it was fine.", ["Ana"])
    assert mentions_private("That was ANA's idea.", ["ana"])
    # With dots, apostrophes, or internal spaces it still matches mid-sentence.
    assert mentions_private("We sold through market.co last year.", ["market.co"])
    assert not mentions_private("We sold through marketXco last year.", ["market.co"])
    assert mentions_private("I worked at O'Connor's for two years.", ["O'Connor's"])
    assert mentions_private("Trabajé para ACME\n  corp en 2020.", ["Acme Corp"])
    assert not mentions_private("Trabajé para Acme Corporation.", ["Acme Corp"])


def test_mentions_private_ignores_accents_and_typographic_apostrophes():
    # When rewriting in English, Claude often drops accents or uses curly apostrophes: the name still matches.
    assert mentions_private("I worked at O'Connor’s for two years.", ["O'Connor's"])
    assert mentions_private("I worked at O'Connor's for two years.", ["O'Connor’s"])
    assert mentions_private("I worked at O'Connorʼs and O'Connor`s and O'Connor´s.", ["O'Connor's"])
    assert mentions_private("I built the billing service for Cafe Sol.", ["Café Sol"])
    assert mentions_private("Trabajé para CAFÉ SOL en 2020.", ["Cafe Sol"])
    assert mentions_private("Lo pidió Muñoz.", ["Munoz"]) and mentions_private("Lo pidió Munoz.", ["Muñoz"])
    assert mentions_private("I worked at Acme\u200bCorp.", ["AcmeCorp"])
    assert mentions_private("I worked at Acme\ufeffCorp.", ["AcmeCorp"])
    # Still whole-word only: stripping the accent does not make it match inside another word.
    assert not mentions_private("I told the managers about it.", ["Ána"])
    assert not mentions_private("I worked at OConnors for two years.", ["O'Connor’s"])


def test_built_with_has_the_three_options():
    assert set(BUILT_WITH) == {"by_hand", "claude_code", "vibe_coding"}
    assert built_with_label("by_hand", locale="en") == "by hand"
    assert built_with_label("by_hand", locale="es") == "a mano"
    assert built_with_label("unknown") == "unknown"


def test_story_categories_in_order():
    assert list(STORY_CATEGORIES) == ["hard_bug", "conflict", "failure", "achievement", "fast_learning", "leadership",
                                      "ai_work"]
    assert STORY_CATEGORIES["ai_work"].label == "Trabajar con IA"
    assert story_category_label("ai_work", locale="en") == "Working with AI"
    assert story_category_label("ai_work", locale="es") == "Trabajar con IA"
    assert story_category_label("unknown") == "unknown"
    assert STORY_CATEGORIES["failure"].english == "a failure or a mistake"


def test_parse_story_questions_keeps_up_to_four():
    raw = json.dumps({"questions": ["  ¿Qué hiciste tú?  ", "", "   ", "¿Cuántas tiendas?", "¿Cómo terminó?",
                                    "¿Qué harías hoy?", "¿Hacia dónde iría?"]})
    assert parse_story_questions(raw) == ("¿Qué hiciste tú?", "¿Cuántas tiendas?", "¿Cómo terminó?",
                                          "¿Qué harías hoy?")
    assert len(parse_story_questions(raw)) == QUESTIONS_MAX
    for bad in ("no es json", '{"preguntas": ["x"]}', '{"questions": ["  ", ""]}', '{"questions": "una"}'):
        with pytest.raises(StoryParseError):
            parse_story_questions(bad)


def draft_with(**fields) -> dict:
    return {**json.loads(VALID_STORY_DRAFT), **fields}


def test_parse_story_draft_trims_and_cuts_lists():
    raw = json.dumps(draft_with(
        title="  Sincronización  ",
        key_points=[{"text": f"  Punto {i}  ", "cue": f" guía {i} "} for i in range(8)] + [{"text": " ", "cue": "x"}],
        english="  I cached the catalog locally.  ",
        terms=[{"term": "  ", "meaning": "nada"}, {"term": " offline-first ", "meaning": " sin conexión "}],
        next_steps=["", "  Escalar a más tiendas  ", "b", "c", "d"],
        questions=[f" Question {i}? " for i in range(10)],
    ))
    draft = parse_story_draft(f"Aquí va:\n{raw}")
    assert draft.title == "Sincronización" and draft.english == "I cached the catalog locally."
    assert len(draft.key_points) == KEY_POINTS_MAX
    assert (draft.key_points[0].text, draft.key_points[0].cue) == ("Punto 0", "guía 0")
    assert [(t.term, t.meaning) for t in draft.terms] == [("offline-first", "sin conexión")]
    assert draft.next_steps == ["Escalar a más tiendas", "b", "c"]
    assert len(draft.questions) == INTERVIEW_QUESTIONS_MAX and draft.questions[0] == "Question 0?"


@pytest.mark.parametrize("raw", [
    "no hay json aquí",
    json.dumps(draft_with(questions=["  "])),
    json.dumps(draft_with(english="   ")),
    json.dumps(draft_with(key_points=[])),
    json.dumps(draft_with(title="")),
    json.dumps({"title": "Sin el resto"}),
])
def test_invalid_story_draft_raises(raw):
    with pytest.raises(StoryParseError):
        parse_story_draft(raw)


def test_parse_story_draft_rejects_a_private_name():
    raw = json.dumps(draft_with(english="I built the sync service for ACME."))
    with pytest.raises(PrivateNameError, match='uses a private name not to say aloud: "Acme"'):
        parse_story_draft(raw, private_names=["", "Acme"])
    assert issubclass(PrivateNameError, StoryParseError)
    assert parse_story_draft(raw).english == "I built the sync service for ACME."
    assert parse_story_draft(raw, private_names=["Ac", "Syn"]).english == "I built the sync service for ACME."
    cue = draft_with(key_points=[{"text": "Lo hice", "cue": "acme"}])
    with pytest.raises(StoryParseError):
        validate_draft(cue, private_names=["Acme"])


def test_validate_draft_errors_are_localized():
    with pytest.raises(ValueError, match="English version"):
        validate_draft(draft_with(english=""))
    with pytest.raises(ValueError, match="expected shape"):
        validate_draft(draft_with(key_points=[{"text": "sin palabra guía"}]))


@pytest.mark.parametrize("level,tier", [(1, "full"), (7, "full"), (8, "cues"), (14, "cues"), (15, "none"),
                                        (20, "none")])
def test_help_tier_by_level(level, tier):
    assert help_tier(level) == tier


def make_project(**changes) -> Project:
    values = dict(id=1, name="AcmePay", stack="TypeScript, Postgres", built_with="claude_code",
                  contribution="Las validaciones y la arquitectura", use_in_stories=True,
                  private_names=("Acme", "Globex"), sources=(),
                  facts=(Fact(1, 1, "Corre en un contenedor Docker", "approved", "manual"),
                         Fact(2, 1, "Tiene 10.000 usuarios", "proposed", "sources")))
    values.update(changes)
    return Project(**values)


def test_format_project_for_story_has_the_approved_facts_only():
    block = format_project_for_story(make_project())
    assert "AcmePay" in block and "TypeScript, Postgres" in block
    assert "How it was built: built with Claude Code (the candidate directed the AI)" in block
    assert "Las validaciones y la arquitectura" in block
    assert "- Corre en un contenedor Docker" in block and "10.000 usuarios" not in block
    assert "Acme, Globex" in block
    assert format_project_for_story(None) == "(no project)"
    bare = format_project_for_story(make_project(stack=" ", contribution="", private_names=(), facts=()))
    assert "(none)" in bare


def test_format_clarifications_marks_missing_answers():
    items = [Clarification("¿Qué hiciste tú?", " Todo el frontend "), Clarification("¿Cuántas tiendas?", "  ")]
    text = format_clarifications(items)
    assert "Q: ¿Qué hiciste tú?\nA: Todo el frontend" in text
    assert "Q: ¿Cuántas tiendas?\nA: (no answer)" in text
    assert format_clarifications([]) == "(none)"


# --- The practice round ---

@pytest.mark.parametrize("level,follow_ups", [(1, 1), (7, 1), (8, 2), (20, 2)])
def test_follow_ups_by_level(level, follow_ups):
    assert follow_ups_for(level) == follow_ups


def story_answers() -> list[AnsweredQuestion]:
    """The story telling, a clarification request on the follow-up (excluded), and the answer to the follow-up."""
    return [
        AnsweredQuestion("Tell me about a project you're proud of.", "The nodes stopped syncing without a network.",
                         wpm=120.0, fillers=3, content_note="La contó entera.", corrections=[], doubtful=("nodes",),
                         long_pauses=2),
        AnsweredQuestion("How would that work with fifty stores?", "Sorry, could you repeat?", wpm=90.0, fillers=0,
                         content_note="", corrections=[], excluded=True),
        AnsweredQuestion("Sure: how would it work with fifty stores?", "I would sync the catalog in the background.",
                         wpm=110.0, fillers=1, content_note="Respondió con contenido.", corrections=[]),
    ]


def help_line(message: str) -> str:
    return next(line for line in message.splitlines() if line.startswith("ON-SCREEN HELP"))


def test_story_result_message_has_every_answer_the_prepared_version_and_the_help():
    draft = StoryDraft.model_validate(json.loads(VALID_STORY_DRAFT))
    message = build_story_result_message(story_answers(), draft, "cues", True, language="Spanish")
    assert message.startswith(STORY_RESULT_HEADER) and f'"{draft.title}"' in message
    assert ('TELLING. INTERVIEWER QUESTION:\n"Tell me about a project you\'re proud of."\nANSWER:\n'
            '"The nodes stopped syncing without a network."') in message
    assert 'BEFORE FOLLOW-UP 1 THEY ASKED FOR CLARIFICATION: "Sorry, could you repeat?"' in message
    assert ('FOLLOW-UP 1:\n"Sure: how would it work with fifty stores?"\nANSWER:\n'
            '"I would sync the catalog in the background."') in message
    assert message.index("TELLING.") < message.index("ASKED FOR CLARIFICATION") < message.index("FOLLOW-UP 1:")
    assert "FOLLOW-UP 2" not in message and "\nQUESTION 1:" not in message
    assert draft.english in message
    assert all(f"- {point.text}" in message for point in draft.key_points)
    assert "DATA: 120 words/min, 2 long pauses, 3 fillers" in message
    assert "DATA: 110 words/min, 0 long pauses, 1 fillers" in message
    assert "Doubtful recognition words (may be Whisper errors, not the candidate's): nodes." in message
    line = help_line(message)
    assert "only cue words" in line and 'opened "show points"' in line and "did not open" not in line
    assert "never evaluate them or cite them as candidate mistakes" in message  # the doubtful-words rule
    assert "in Spanish" in message
    for key in ('"score"', '"summary"', '"structure"', '"situation"', '"role"', '"action"', '"result"', '"next"',
                '"warnings"', '"blame"', '"private_name"', '"ai_overclaim"', '"next_tip"'):
        assert key in message
    assert '"show points"' not in help_line(build_story_result_message(story_answers(), draft, "full", False))
    hidden = help_line(build_story_result_message(story_answers(), draft, "none", False))
    assert "none" in hidden and 'did not open "show points"' in hidden


def test_story_result_message_marks_a_clarification_before_the_story():
    draft = StoryDraft.model_validate(json.loads(VALID_STORY_DRAFT))
    first, *_ = story_answers()
    asked = AnsweredQuestion("Tell me about a project.", "Which project?", wpm=80.0, fillers=0, content_note="",
                             corrections=[], excluded=True)
    message = build_story_result_message([asked, first], draft, "full", False, language="English")
    assert 'BEFORE THE TELLING THEY ASKED FOR CLARIFICATION: "Which project?"' in message
    assert "TELLING. INTERVIEWER QUESTION" in message
    assert "Spanish" not in message


def test_parse_story_result_clamps_and_drops_unknown_warnings():
    valid = json.loads(VALID_STORY_RESULT)
    raw = json.dumps({**valid, "score": 9, "warnings": [{"kind": " Private_Name", "quote": "at Acme"},
                                                        {"kind": "tone", "quote": "whatever"}]})
    result = parse_story_result(f"Aquí está:\n```json\n{raw}\n```")
    assert result.score == 5
    assert [(w.kind, w.quote, w.suggestion) for w in result.warnings] == [("private_name", "at Acme", "")]
    assert (result.structure.situation, result.structure.next) == (True, False)
    assert parse_story_result(json.dumps({**valid, "score": 0})).score == 1
    assert parse_story_result(json.dumps({k: v for k, v in valid.items() if k != "warnings"})).warnings == []
    assert parse_story_result(VALID_STORY_RESULT).model_dump() == valid
    structure = {k: v for k, v in valid["structure"].items() if k != "next"}
    for bad in ("no es json", json.dumps({**valid, "structure": structure}), json.dumps({**valid, "score": "x"}),
                json.dumps({k: v for k, v in valid.items() if k != "next_tip"})):
        with pytest.raises(StoryParseError):
            parse_story_result(bad)


def test_a_warning_without_a_quote_never_loses_the_story_result():
    valid = json.loads(VALID_STORY_RESULT)
    raw = json.dumps({**valid, "warnings": [{"kind": "blame", "quote": None}, {"kind": "blame"},
                                            {"kind": "blame", "quote": "the QA team broke it", "suggestion": None}]})
    result = parse_story_result(raw)
    assert [(w.kind, w.quote, w.suggestion) for w in result.warnings] == [("blame", "the QA team broke it", "")]
    assert result.summary == valid["summary"]
    assert parse_story_result(json.dumps({**valid, "warnings": None})).warnings == []


def test_story_result_constants():
    assert STORY_RESULT_HEADER == "STORY RESULT" and STORY_RESULT_TIMEOUT_S == 60.0
    assert FIX_STORY_RESULT_MESSAGE == (
        "Your previous reply was not valid JSON matching the requested story result shape. "
        "Return ONLY the corrected JSON object, with no additional text.")
