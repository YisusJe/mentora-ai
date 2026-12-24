import pytest

from app.voice.stt import FILLER_PROMPT, whisper_prompt


@pytest.mark.parametrize("vocabulary", [None, []])
def test_no_vocabulary_keeps_filler_prompt(vocabulary):
    assert whisper_prompt(vocabulary) == FILLER_PROMPT


def test_vocabulary_goes_inside_the_disfluent_prompt():
    prompt = whisper_prompt(["LEC", "Worlds"])
    assert prompt.startswith("Umm, so, uh,")
    assert "LEC, Worlds" in prompt
    assert prompt == "Umm, so, uh, LEC, Worlds... hmm, let me think, uh, I was, like, working on it, you know."
