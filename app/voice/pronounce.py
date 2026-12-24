"""Phoneme-based pronunciation scoring: word classification, per-word phonemes, turn analysis,
`misheard` verification, and target-word evaluation."""
import difflib
import logging
import math
import re
from collections import Counter
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

import numpy as np

from app.coach.catalog import Catalog, Rule
from app.config import Settings
from app.i18n import WarningSpec, warning
from app.voice.audio import SAMPLE_RATE
from app.voice.fluency import is_filler
from app.voice.phones import (
    NOT_FINAL,
    WEAK_FORMS,
    Phonemizer,
    align_phones,
    ipa,
    is_vowel,
    normalize_phones,
    phone_cost,
    similarity,
    word_key,
)
from app.voice.types import Word

log = logging.getLogger(__name__)

PHONEME_MODEL = "facebook/wav2vec2-lv-60-espeak-cv-ft"
PHONEME_CHUNK_S = 15.0  # audio chunks for the model (calibrated: 8/8 cases, 812 MiB peak)
CHUNK_SEARCH_S = 1.0  # split point is searched within +-1 s of the nominal boundary
FRAME_S = 0.02  # one model output frame

EPENTHETIC = frozenset({"e", "ɛ"})
ED_VOWELS = frozenset({"ɪ", "ɛ", "e", "ə", "iː"})

TIME_PENALTY_PER_S = 4.0  # cost per second a phoneme center falls outside the word window
TIME_WINDOW_S = 1.5  # beyond this, the phoneme cannot belong to that word
MAX_UNEXPLAINED = 1  # more unexplained differences: the word was not recognized and its "issues" are noise
MIN_EXPECTED_PHONES = 2
MAX_ISSUES_PER_TURN = 3
CONFIRM_SIMILARITY = 0.75  # a doubtful word is confirmed if produced phones match expected this closely
MISHEARD_MAX_ISSUES = 2
MISHEARD_MAX_HEARD_WORDS = 3  # "heard" is the misheard span: more words are already a phrase (JSON street schema fits)

# (word, categories) -> categories still permitted on that word (Store.allowed_categories)
AllowedCategories = Callable[[str, Sequence[str]], Sequence[str]]


@dataclass(frozen=True)
class Issue:
    category: str
    expected: str  # joined phonemes; "" = nothing
    produced: str  # joined phonemes; "" = nothing


@dataclass
class _Op:
    expected: str | None
    produced: str | None
    pos: int  # position in `expected`; an insertion takes the next expected position
    consumed: bool = False


def _with_positions(ops: Sequence[tuple[str | None, str | None]]) -> list[_Op]:
    out: list[_Op] = []
    pos = 0
    for exp, prod in ops:
        out.append(_Op(exp, prod, pos))
        if exp is not None:
            pos += 1
    return out


def _starts_with_s_cluster(phones: Sequence[str]) -> bool:
    """Starts with s + consonant: where epenthetic e is checked (classify_word and assign_phones)."""
    return len(phones) >= 2 and phones[0] == "s" and not is_vowel(phones[1])


def _isolated(expected: Sequence[str], pos: int) -> bool:
    """Expected vowel not adjacent to another vowel: where espeak and the model can be compared."""
    if not is_vowel(expected[pos]):
        return False
    return not any(0 <= j < len(expected) and is_vowel(expected[j]) for j in (pos - 1, pos + 1))


def _rule_matches(rule: Rule, op: _Op, expected: Sequence[str], first_vowel: int, last_vowel: int) -> bool:
    if op.expected is None:
        return False
    if rule.expected == "consonant":
        if is_vowel(op.expected) or op.expected in NOT_FINAL:
            return False
    elif rule.expected == "vowel":
        if not is_vowel(op.expected):
            return False
    elif op.expected not in rule.expected:
        return False
    if rule.produced:
        if op.produced is None or op.produced not in rule.produced:
            return False
    elif op.produced is not None:
        return False
    if rule.where == "final" and op.pos <= last_vowel:
        return False
    if rule.where == "initial" and op.pos >= first_vowel:
        return False
    if rule.isolated_vowel and not _isolated(expected, op.pos):
        return False
    return True


def classify_word(word: str, expected: Sequence[str], produced: Sequence[str], catalog: Catalog,
                  corrections: bool = False) -> tuple[list[Issue], int]:
    """Catalog issues in the word and count of differences not explained by the catalog. `corrections`: the word is
    what the learner said they meant, so `only_in_corrections` categories also count."""
    _, raw_ops = align_phones(expected, produced)
    ops = _with_positions(raw_ops)
    vowel_positions = [i for i, p in enumerate(expected) if is_vowel(p)]
    first_vowel = vowel_positions[0] if vowel_positions else len(expected)
    last_vowel = vowel_positions[-1] if vowel_positions else -1
    kinds = {c.kind for c in catalog.categories.values()}
    kind_ids = {c.kind: c.id for c in catalog.categories.values() if c.kind}
    found: list[tuple[int, Issue]] = []  # (op index, issue), to sort by appearance

    # 1. Omitted syllable: run of deletions with an isolated vowel, >= 2 phonemes or reaching the end of the word.
    if "omitted_syllable" in kinds and len(vowel_positions) >= 2:
        i = 0
        while i < len(ops):
            if ops[i].expected is None or ops[i].produced is not None:
                i += 1
                continue
            j = i
            while j < len(ops) and ops[j].expected is not None and ops[j].produced is None:
                j += 1
            run = ops[i:j]
            reaches_end = run[-1].pos == len(expected) - 1
            if any(_isolated(expected, o.pos) for o in run) and (len(run) >= 2 or reaches_end):
                found.append((i, Issue(kind_ids["omitted_syllable"], "".join(o.expected or "" for o in run), "")))
                for o in run:
                    o.consumed = True
            i = j

    # 2. -ed ending: vowel inserted right before final d/t.
    if ("ed_ending" in kinds and word_key(word).endswith("ed") and len(expected) >= 2
            and expected[-1] in ("d", "t") and not is_vowel(expected[-2])):
        final_idx = next((i for i, o in enumerate(ops) if o.expected is not None and o.pos == len(expected) - 1), None)
        if final_idx is not None and not ops[final_idx].consumed:
            start = final_idx
            while start > 0 and ops[start - 1].expected is None:
                start -= 1
            inserted = ops[start:final_idx]
            if any(o.produced in ED_VOWELS for o in inserted):
                tail = ops[final_idx].produced or ""
                found.append((start, Issue(kind_ids["ed_ending"], expected[-1], "".join(o.produced or "" for o in inserted) + tail)))
                for o in inserted:
                    o.consumed = True
                ops[final_idx].consumed = True

    # 3. Epenthesis: an e before s + consonant.
    if "epenthesis" in kinds and _starts_with_s_cluster(expected):
        for i, o in enumerate(ops):
            if o.expected is not None:
                break
            if not o.consumed and o.produced in EPENTHETIC:
                found.append((i, Issue(kind_ids["epenthesis"], "", o.produced or "")))
                o.consumed = True
                break

    # 4. Generic catalog rules, in order; first match wins. Run before free pairs.
    for i, op in enumerate(ops):
        if op.consumed or op.expected is None:
            continue
        for category in catalog.categories.values():
            if category.only_in_corrections and not corrections:
                continue
            if any(_rule_matches(rule, op, expected, first_vowel, last_vowel) for rule in category.rules):
                found.append((i, Issue(category.id, op.expected, op.produced or "")))
                op.consumed = True
                break

    # 5. Unexplained differences.
    unexplained = 0
    for op in ops:
        if op.consumed:
            continue
        if op.expected is not None and op.produced is not None:
            if phone_cost(op.expected, op.produced) == 0:
                continue
            # Quality of a vowel adjacent to another vowel is an arbitrary espeak variant (React, create).
            if is_vowel(op.expected) and is_vowel(op.produced) and not _isolated(expected, op.pos):
                continue
        elif op.expected is not None and is_vowel(op.expected) and not _isolated(expected, op.pos):
            continue  # deletion of a vowel from a sequence
        unexplained += 1

    found.sort(key=lambda item: item[0])
    return [issue for _, issue in found], unexplained


def best_classification(word: str, variants: Sequence[Sequence[str]], produced: Sequence[str],
                        catalog: Catalog, corrections: bool = False) -> tuple[list[Issue], int, tuple[str, ...]]:
    """First variant (espeak's) and, in order, another (weak form, Kokoro's, or a mix) only if strictly better
    overall: no more unexplained differences and no more issues, and fewer of at least one. Thus an extra form only
    removes errors and never turns a difference that was unexplained under espeak into an issue (content spoken with
    /o/ vs Kokoro's adjective kənˈtɛnt)."""
    best: tuple[list[Issue], int, tuple[str, ...]] | None = None
    for variant in variants:
        issues, unexplained = classify_word(word, variant, produced, catalog, corrections)
        if best is None or (unexplained <= best[1] and len(issues) <= len(best[0])
                            and (unexplained, len(issues)) != (best[1], len(best[0]))):
            best = (issues, unexplained, tuple(variant))
    if best is None:
        raise ValueError("best_classification requires at least one expected variant.")
    return best


@dataclass(frozen=True)
class Phone:
    symbol: str
    start: float
    end: float


@dataclass(frozen=True)
class WordPhones:
    produced: tuple[str, ...]
    start: float | None  # start of first assigned phoneme; None if none assigned
    end: float | None  # end of last assigned phoneme


@dataclass(frozen=True)
class WordAnalysis:
    index: int
    word: str
    expected: tuple[str, ...]  # variant chosen by best_classification; () if the word has no letters
    produced: tuple[str, ...]
    start: float | None
    end: float | None
    issues: tuple[Issue, ...]
    unexplained: int
    similarity: float  # highest across all expected variants
    doubtful: bool
    confirmed: bool  # doubtful word whose phonemes confirm the word Whisper heard


@dataclass(frozen=True)
class PronunciationIssue:
    """A pronunciation issue as seen by the UI, Coach, and database."""

    indices: tuple[int, ...]
    word: str
    expected_ipa: str
    produced_ipa: str
    categories: tuple[str, ...]
    start: float | None
    end: float | None
    meant: str | None = None  # the word the learner meant, if from `misheard`

    def to_dict(self) -> dict:
        return {
            "indices": list(self.indices), "word": self.word, "expected_ipa": self.expected_ipa,
            "produced_ipa": self.produced_ipa, "categories": list(self.categories),
            "start": self.start, "end": self.end, "meant": self.meant,
        }


@dataclass(frozen=True)
class TurnPronunciation:
    words: tuple[WordAnalysis, ...]
    issues: tuple[PronunciationIssue, ...]
    confirmed: tuple[int, ...]

    def to_dict(self) -> dict:
        return {"issues": [issue.to_dict() for issue in self.issues], "confirmed": list(self.confirmed)}


@dataclass(frozen=True)
class MisheardCheck:
    heard: str
    meant: str
    verdict: str  # "pronunciation_error" | "whisper_error" | "not_pronunciation" | "not_found"
    issue: PronunciationIssue | None


@dataclass(frozen=True)
class WordResult:
    verdict: str  # "ok" | "fail" | "unclear"
    produced_ipa: str  # "" if there are no phonemes for the word
    expected_ipa: str
    issues: tuple[Issue, ...]
    start: float | None
    end: float | None


_MATCH, _DELETE, _INSERT = 0, 1, 2


def _normalize_timed(phones: Sequence[Phone]) -> list[Phone]:
    """`normalize_phones` preserving timestamps: a split symbol inherits the original's timestamps."""
    parts = [Phone(part, p.start, p.end) for p in phones for part in normalize_phones([p.symbol])]
    # With symbols already split and renamed, normalizing only removes phonemes (repeated offglides, support vowels),
    # so what remains is a subsequence of `parts`.
    kept: list[Phone] = []
    pos = 0
    for symbol in normalize_phones([p.symbol for p in parts]):
        while parts[pos].symbol != symbol:
            pos += 1
        kept.append(parts[pos])
        pos += 1
    return kept


def _time_penalty(word: Word, center: float) -> float:
    outside = max(word.start - center, center - word.end, 0.0)
    return math.inf if outside > TIME_WINDOW_S else TIME_PENALTY_PER_S * outside


def assign_phones(words: Sequence[Word], expected: Sequence[Sequence[str]],
                  phones: Sequence[Phone]) -> list[WordPhones]:
    """Assign produced phonemes to Whisper's words.

    Global DP alignment between expected phonemes of all words (`expected`, one per word) and produced ones. Aligning
    a phoneme with a word costs, in addition to `phone_cost`, TIME_PENALTY_PER_S per second its center falls outside
    the word's Whisper window, and is impossible beyond TIME_WINDOW_S. Timestamps alone do not work: Whisper includes
    preceding silence in its windows.
    """
    produced = _normalize_timed(phones)
    flat = [(symbol, w) for w, seq in enumerate(expected) for symbol in seq]
    n, m = len(flat), len(produced)
    centers = [(p.start + p.end) / 2 for p in produced]
    penalties = [[_time_penalty(word, c) for c in centers] for word in words]
    costs: dict[tuple[str, str], float] = {}

    # back[i][j]: last step to (i, j); on ties, match first, then deletion, then insertion.
    back = [bytearray([_INSERT]) * (m + 1)]
    prev = [float(j) for j in range(m + 1)]
    for i in range(1, n + 1):
        symbol, w = flat[i - 1]
        row_penalty = penalties[w]
        cur = [float(i)] + [0.0] * m
        moves = bytearray([_DELETE]) * (m + 1)
        for j in range(1, m + 1):
            best = prev[j] + 1
            if cur[j - 1] + 1 < best:
                best = cur[j - 1] + 1
                moves[j] = _INSERT
            penalty = row_penalty[j - 1]
            if penalty != math.inf:
                pair = (symbol, produced[j - 1].symbol)
                cost = costs.get(pair)
                if cost is None:
                    cost = costs[pair] = phone_cost(*pair)
                diagonal = prev[j - 1] + cost + penalty
                if diagonal <= best:
                    best = diagonal
                    moves[j] = _MATCH
            cur[j] = best
        back.append(moves)
        prev = cur

    matched: list[int | None] = [None] * m  # word index of each matched produced phoneme
    i, j = n, m
    while i > 0 or j > 0:
        move = back[i][j]
        if move == _MATCH:
            matched[j - 1] = flat[i - 1][1]
            i, j = i - 1, j - 1
        elif move == _DELETE:
            i -= 1
        else:
            j -= 1

    # Unmatched produced phonemes (insertions) belong to their neighbors' word if both sides are the same word; at a
    # boundary they are discarded, except an epenthetic e right before a word starting with s + consonant.
    owner = list(matched)
    next_match: list[int | None] = [None] * m
    following = None
    for j in range(m - 1, -1, -1):
        next_match[j] = following
        if matched[j] is not None:
            following = j
    previous = None
    for j in range(m):
        if matched[j] is not None:
            previous = matched[j]
            continue
        after = next_match[j]
        after_word = matched[after] if after is not None else None
        if previous is not None and previous == after_word:
            owner[j] = previous
        elif (after_word is not None and after == j + 1 and produced[j].symbol in EPENTHETIC
              and _starts_with_s_cluster(expected[after_word]) and penalties[after_word][j] != math.inf):
            owner[j] = after_word

    groups: list[list[Phone]] = [[] for _ in words]
    for phone, w in zip(produced, owner):
        if w is not None:
            groups[w].append(phone)
    return [
        WordPhones(tuple(p.symbol for p in g), g[0].start if g else None, g[-1].end if g else None)
        for g in groups
    ]


def _display(text: str) -> str:
    """Word stripped of leading/trailing punctuation while keeping case (what `word_key` leaves, without lowercasing)."""
    return re.sub(r"^[^\w]+|[^\w]+$", "", text)


def _categories(issues: Sequence[Issue]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(issue.category for issue in issues))


def _phones_per_word(words: Sequence[Word], phones: Sequence[Phone],
                     phonemizer: Phonemizer) -> tuple[list[tuple[tuple[str, ...], ...]], list[WordPhones]]:
    """Expected variants of each word and its produced phonemes (aligned using the first variant)."""
    variants = [phonemizer.expected(w.text) for w in words]
    return variants, assign_phones(words, [v[0] if v else () for v in variants], phones)


def _analyze_word(index: int, word: Word, variants: Sequence[Sequence[str]], phones: WordPhones, doubtful: bool,
                  catalog: Catalog) -> WordAnalysis:
    if not variants:  # no letters (standalone punctuation): nothing to compare and not a candidate
        return WordAnalysis(index, word.text, (), phones.produced, phones.start, phones.end, (), 0, 0.0,
                            doubtful, False)
    issues, unexplained, chosen = best_classification(word.text, variants, phones.produced, catalog)
    # Confirming a doubtful word only requires what was spoken to resemble any of its forms (espeak's or a weak one).
    score = max(similarity(variant, phones.produced) for variant in variants)
    return WordAnalysis(index, word.text, chosen, phones.produced, phones.start, phones.end, tuple(issues),
                        unexplained, score, doubtful, doubtful and score >= CONFIRM_SIMILARITY)


def _is_candidate(analysis: WordAnalysis) -> bool:
    """Word eligible to be flagged in the turn."""
    return (
        bool(analysis.issues)
        and bool(analysis.produced)  # all deleted looks like an omitted syllable: not a real measurement
        and not is_filler(analysis.word)
        # Function words (the, that, with) used to fill every slot and practicing them in sentences makes no sense.
        and word_key(analysis.word) not in WEAK_FORMS
        and len(analysis.expected) >= MIN_EXPECTED_PHONES
        and analysis.unexplained <= MAX_UNEXPLAINED
        and (not analysis.doubtful or analysis.confirmed)
    )


def _without_blocked(analysis: WordAnalysis, allowed: AllowedCategories) -> WordAnalysis | None:
    """Candidate with only issues from categories permitted on its word; None if none remain."""
    permitted = set(allowed(analysis.word, _categories(analysis.issues)))
    kept = tuple(issue for issue in analysis.issues if issue.category in permitted)
    return replace(analysis, issues=kept) if kept else None


def analyze_turn(words: Sequence[Word], phones: Sequence[Phone], catalog: Catalog, phonemizer: Phonemizer,
                 doubtful: Sequence[int], priority: Sequence[str] = (),
                 allowed: AllowedCategories | None = None, skip: Collection[int] = ()) -> TurnPronunciation:
    """Analyze each word in the turn and pick up to MAX_ISSUES_PER_TURN issues, prioritizing repeated categories.

    `doubtful`: indices of Whisper's doubtful words. `priority`: user's weak sounds (tie-breaker).
    `allowed(word, categories)`: categories still permitted on that word (user false alarms block them). Applied
    before scoring and slot-filling; `words` retains the full analysis.
    `skip`: indices that are never candidates (nor occupy one of the slots).
    """
    variants, assigned = _phones_per_word(words, phones, phonemizer)
    doubtful_set = set(doubtful)
    analyses = tuple(
        _analyze_word(i, word, word_variants, word_phones, i in doubtful_set, catalog)
        for i, (word, word_variants, word_phones) in enumerate(zip(words, variants, assigned))
    )
    candidates = [a for a in analyses if a.index not in skip and _is_candidate(a)]
    if allowed is not None:
        candidates = [kept for kept in (_without_blocked(a, allowed) for a in candidates) if kept is not None]
    counts = Counter(issue.category for a in candidates for issue in a.issues)
    weak = set(priority)

    def rank(a: WordAnalysis) -> tuple[int, int, float]:
        score = sum(counts[issue.category] + (issue.category in weak) for issue in a.issues)
        return -score, -len(a.issues), -words[a.index].prob

    chosen: list[WordAnalysis] = []
    seen: set[str] = set()
    for candidate in sorted(candidates, key=rank):  # one slot per word: its highest-ranked occurrence
        key = word_key(candidate.word)
        if key in seen:
            continue
        seen.add(key)
        chosen.append(candidate)
        if len(chosen) == MAX_ISSUES_PER_TURN:
            break
    issues = tuple(
        PronunciationIssue((a.index,), _display(a.word), ipa(a.expected), ipa(a.produced), _categories(a.issues),
                           a.start, a.end)
        for a in chosen
    )
    return TurnPronunciation(analyses, issues, tuple(a.index for a in analyses if a.confirmed))


@dataclass(frozen=True)
class WordVerdict:
    """Verdict for a word changed by the user when correcting the transcript."""

    index: int
    word: str
    verdict: str  # "whisper_error", "pronunciation_error", "not_pronunciation", or "unchecked"
    expected_ipa: str
    produced_ipa: str  # "" if no phoneme was heard
    categories: tuple[str, ...]
    issue: PronunciationIssue | None


def reanalyze_turn(words: Sequence[Word], phones: Sequence[Phone], catalog: Catalog, phonemizer: Phonemizer,
                   changed: Collection[int], priority: Sequence[str] = (),
                   allowed: AllowedCategories | None = None) -> tuple[TurnPronunciation, list[WordVerdict]]:
    """Re-align turn phonemes to corrected words and give a verdict for each changed word.

    Normal scoring excludes changed words (they do not take slots). Each one is checked against its expected form as
    in `misheard`, but with correction categories (`corrections=True`): "unchecked" if it is a filler, a function
    word, or has no phonemes."""
    analysis = analyze_turn(words, phones, catalog, phonemizer, (), priority, allowed, skip=changed)
    verdicts: list[WordVerdict] = []
    for i in sorted(changed):
        variants = phonemizer.expected(words[i].text)
        if not variants:  # no letters: nothing to compare
            continue
        a = analysis.words[i]
        word = _display(a.word)
        if is_filler(a.word) or word_key(a.word) in WEAK_FORMS or not a.produced:
            verdicts.append(WordVerdict(i, word, "unchecked", ipa(variants[0]),
                                        ipa(a.produced) if a.produced else "", (), None))
            continue
        verdict, issues, chosen = _misheard_verdict(word, variants, a.produced, catalog, corrections=True)
        categories = _categories(issues)
        if verdict == "pronunciation_error" and allowed is not None:
            permitted = set(allowed(a.word, categories))
            categories = tuple(c for c in categories if c in permitted)
            if not categories:
                verdict = "not_pronunciation"
        issue = None
        if verdict == "pronunciation_error":
            issue = PronunciationIssue((i,), word, ipa(chosen), ipa(a.produced), categories, a.start, a.end,
                                       meant=word)
        verdicts.append(WordVerdict(i, word, verdict, ipa(chosen), ipa(a.produced), categories, issue))
    return analysis, verdicts


def _find_spans(words: Sequence[WordAnalysis], keys: Sequence[str]) -> list[list[int]]:
    """Indices of each occurrence of 1 to MISHEARD_MAX_HEARD_WORDS consecutive words (by `word_key`), in order."""
    if not 1 <= len(keys) <= MISHEARD_MAX_HEARD_WORDS:
        return []
    return [list(range(start, start + len(keys))) for start in range(len(words) - len(keys) + 1)
            if all(word_key(words[start + k].word) == key for k, key in enumerate(keys))]


def _changed_positions(heard_keys: Sequence[str], meant_keys: Sequence[str]) -> tuple[list[int], int] | None:
    """Which part of `heard` is compared with which word of `meant`: (positions in `heard`, position in `meant`).

    With the same word count, only the changed word (JSON street schema -> JSON strict schema: street -> strict);
    with a different count, all of `heard` against `meant` (call it -> called). What is compared in `meant` must be
    ONE word, the one to be practiced later: if several (or none) change, or `meant` has multiple words, None.
    """
    if len(heard_keys) == len(meant_keys):
        changed = [k for k, (h, m) in enumerate(zip(heard_keys, meant_keys)) if h != m]
        return (changed, changed[0]) if len(changed) == 1 else None
    if len(meant_keys) != 1:
        return None
    return list(range(len(heard_keys))), 0


def _misheard_verdict(target: str, variants: Sequence[Sequence[str]], produced: Sequence[str],
                      catalog: Catalog, corrections: bool = False) -> tuple[str, list[Issue], tuple[str, ...]]:
    """Produced vs expected for the intended word: "whisper_error" if it matches, "pronunciation_error" if the
    differences are 1-MISHEARD_MAX_ISSUES catalog issues, and "not_pronunciation" otherwise."""
    issues, unexplained, chosen = best_classification(target, variants, produced, catalog, corrections)
    if unexplained == 0 and not issues:
        return "whisper_error", issues, chosen
    if unexplained > 0 or len(issues) > MISHEARD_MAX_ISSUES:
        return "not_pronunciation", [], chosen
    return "pronunciation_error", issues, chosen


def verify_misheard(analysis: TurnPronunciation, heard: str, meant: str, catalog: Catalog,
                    phonemizer: Phonemizer, covered: Collection[int] = ()) -> MisheardCheck:
    """Check a Coach `misheard` hypothesis using the phonemes.

    `heard` has 1 to MISHEARD_MAX_HEARD_WORDS consecutive words from the transcript; from `meant`, a single word is
    compared (see `_changed_positions`). What was spoken in that span is classified against it: if it matches,
    Whisper misheard; if differences are 1-MISHEARD_MAX_ISSUES catalog issues, it is a pronunciation error on that
    word; otherwise it is not pronunciation (grammar or another word) and nothing is recorded.

    If `heard` appears multiple times, use the first occurrence whose span is not in `covered` (words that already
    have an issue in the turn); if all are covered, use the first.
    """
    heard_keys = [key for key in (word_key(t) for t in heard.split()) if key]
    meant_tokens = [t for t in meant.split() if word_key(t)]
    spans = _find_spans(analysis.words, heard_keys)
    if not spans:
        return MisheardCheck(heard, meant, "not_found", None)
    positions = _changed_positions(heard_keys, [word_key(t) for t in meant_tokens])
    if positions is None:
        return MisheardCheck(heard, meant, "not_pronunciation", None)
    heard_positions, meant_position = positions
    candidates = [[span[k] for k in heard_positions] for span in spans]
    span = next((c for c in candidates if not set(c) & set(covered)), candidates[0])
    target = _display(meant_tokens[meant_position])
    variants = phonemizer.expected(target)
    produced = tuple(p for k in span for p in analysis.words[k].produced)
    # Function words are never flagged, not even via misheard (wit -> with).
    if word_key(target) in WEAK_FORMS or not variants or not produced:
        return MisheardCheck(heard, meant, "not_pronunciation", None)

    verdict, issues, chosen = _misheard_verdict(target, variants, produced, catalog)
    if verdict != "pronunciation_error":
        return MisheardCheck(heard, meant, verdict, None)
    starts = [analysis.words[k].start for k in span if analysis.words[k].start is not None]
    ends = [analysis.words[k].end for k in span if analysis.words[k].end is not None]
    issue = PronunciationIssue(tuple(span), target, ipa(chosen), ipa(produced), _categories(issues),
                               min(starts) if starts else None, max(ends) if ends else None, meant=target)
    return MisheardCheck(heard, meant, "pronunciation_error", issue)


def _span_in_sentence(key: str, sentence: str, words: Sequence[Word]) -> list[int] | None:
    """Transcript words occupying the place of the target word (`key`) in the known sentence, when Whisper wrote it as
    another word (strict -> street). Both `word_key` sequences are aligned with difflib and the span replacing the
    word is taken: with equal word counts on each side, the word at the same position; with different counts, all of
    Whisper's span if the sentence span is just the word and Whisper's has at most MISHEARD_MAX_HEARD_WORDS
    (call it -> called), as in `misheard`. None if Whisper wrote nothing in its place or the span is ambiguous."""
    sentence_keys = [k for k in (word_key(t) for t in sentence.split()) if k]
    if key not in sentence_keys:
        return None
    position = sentence_keys.index(key)
    heard = [(i, k) for i, k in ((i, word_key(w.text)) for i, w in enumerate(words)) if k]
    matcher = difflib.SequenceMatcher(None, sentence_keys, [k for _, k in heard], autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if not i1 <= position < i2:
            continue
        if tag != "replace":
            return None
        if i2 - i1 == j2 - j1:
            return [heard[j1 + position - i1][0]]
        if i2 - i1 == 1 and j2 - j1 <= MISHEARD_MAX_HEARD_WORDS:
            return [heard[j][0] for j in range(j1, j2)]
        return None
    return None


def evaluate_word(target: str, words: Sequence[Word], phones: Sequence[Phone], catalog: Catalog,
                  phonemizer: Phonemizer, sentence: str = "") -> WordResult:
    """Evaluate the target word in a practice recording: its first occurrence in the transcript.

    If Whisper wrote it as another word (said /stɹiːt/ and wrote "street"), look it up by its position in the read
    sentence (`sentence`, see `_span_in_sentence`) and compare what was spoken there against it like a `misheard`
    hypothesis: 1-MISHEARD_MAX_ISSUES catalog issues is a fail, no differences is ok (Whisper misheard), and anything
    else is "unclear" (it was not that word)."""
    target_variants = phonemizer.expected(target)
    expected_ipa = ipa(target_variants[0]) if target_variants else ""
    if not target_variants:
        return WordResult("unclear", "", expected_ipa, (), None, None)
    key = word_key(target)
    index = next((i for i, w in enumerate(words) if word_key(w.text) == key), None)
    if index is None:
        return _evaluate_rewritten(target, target_variants, words, phones, catalog, phonemizer, sentence)
    word_phones = _phones_per_word(words, phones, phonemizer)[1][index]
    if not word_phones.produced:
        return WordResult("unclear", "", expected_ipa, (), None, None)
    issues, unexplained, chosen = best_classification(target, target_variants, word_phones.produced, catalog)
    if unexplained > MAX_UNEXPLAINED:
        # Phonemes do not fit the word: its "issues" would be alignment noise.
        return WordResult("unclear", ipa(word_phones.produced), ipa(chosen), (), word_phones.start, word_phones.end)
    return WordResult("fail" if issues else "ok", ipa(word_phones.produced), ipa(chosen), tuple(issues),
                      word_phones.start, word_phones.end)


def _evaluate_rewritten(target: str, variants: Sequence[Sequence[str]], words: Sequence[Word],
                        phones: Sequence[Phone], catalog: Catalog, phonemizer: Phonemizer, sentence: str) -> WordResult:
    """Target word that Whisper wrote as another: what was spoken in its place in the sentence, under the `misheard` rule."""
    expected_ipa = ipa(variants[0])
    span = _span_in_sentence(word_key(target), sentence, words)
    if span is None:
        return WordResult("unclear", "", expected_ipa, (), None, None)
    assigned = _phones_per_word(words, phones, phonemizer)[1]
    produced = tuple(p for k in span for p in assigned[k].produced)
    if not produced:
        return WordResult("unclear", "", expected_ipa, (), None, None)
    starts = [assigned[k].start for k in span if assigned[k].start is not None]
    ends = [assigned[k].end for k in span if assigned[k].end is not None]
    start, end = min(starts), max(ends)
    verdict, issues, chosen = _misheard_verdict(target, variants, produced, catalog)
    if verdict == "not_pronunciation":
        return WordResult("unclear", ipa(produced), ipa(chosen), (), start, end)
    return WordResult("fail" if issues else "ok", ipa(produced), ipa(chosen), tuple(issues), start, end)


class PhonemeRecognizer(Protocol):
    def phonemes(self, samples: np.ndarray) -> list[Phone]: ...


def chunk_bounds(samples: np.ndarray, chunk_s: float = PHONEME_CHUNK_S, search_s: float = CHUNK_SEARCH_S,
                 sample_rate: int = SAMPLE_RATE) -> list[int]:
    """[0, split1, ..., len(samples)]. Each split is the 20 ms frame with lowest mean energy within +-search_s of the
    nominal boundary (a multiple of chunk_s), so a word is not split; all are multiples of the frame."""
    frame = int(round(FRAME_S * sample_rate))
    total = len(samples)
    chunk = int(round(chunk_s / FRAME_S)) * frame
    search = int(round(search_s / FRAME_S)) * frame
    bounds = [0]
    nominal = chunk
    while nominal < total - search:  # a remainder shorter than search_s stays in the previous chunk
        lo, hi = nominal - search, min(nominal + search, total)
        count = (hi - lo) // frame
        energy = np.square(samples[lo:lo + count * frame].astype(np.float64)).reshape(count, frame).mean(axis=1)
        bounds.append(lo + int(np.argmin(energy)) * frame)
        nominal += chunk
    bounds.append(total)
    return bounds


class Wav2Vec2Recognizer:
    """Phonemes with wav2vec2 CTC (espeak) on GPU, with CPU fallback."""

    def __init__(self, model_name: str = PHONEME_MODEL, device: str = "cuda") -> None:
        self.warning: WarningSpec | None = None
        try:
            self._load(model_name, device)
            self.device = device
        except Exception as exc:
            if device == "cpu":
                raise
            log.warning("Phoneme model could not use %s (%s); falling back to CPU.", device, exc)
            self._load(model_name, "cpu")
            self.device = "cpu"
            self.warning = warning("voice.phonemes_cpu")

    def _load(self, model_name: str, device: str) -> None:
        import torch
        from transformers import AutoModelForCTC, AutoProcessor

        self._torch = torch
        self._processor = AutoProcessor.from_pretrained(model_name)
        dtype = torch.float16 if device == "cuda" else torch.float32
        self._model = AutoModelForCTC.from_pretrained(model_name, dtype=dtype).to(device).eval()
        self._device = device
        self._dtype = dtype
        tokenizer = self._processor.tokenizer
        special = set(tokenizer.all_special_ids)
        self._pad_id = tokenizer.pad_token_id
        # id -> symbol; excluding <pad>, <s>, </s>, <unk>, and the word delimiter
        self._symbols = {i: t for t, i in tokenizer.get_vocab().items()
                         if i not in special and t.strip() and t != tokenizer.word_delimiter_token}
        # Warmup: CUDA failures show up on the first inference, not at load time.
        self._piece_phones(np.zeros(SAMPLE_RATE, dtype=np.float32), 0.0)

    def _piece_phones(self, piece: np.ndarray, offset_s: float) -> list[Phone]:
        inputs = self._processor(piece, sampling_rate=SAMPLE_RATE, return_tensors="pt")
        with self._torch.inference_mode():
            logits = self._model(inputs.input_values.to(self._device, self._dtype)).logits
        ids = logits.argmax(-1)[0].tolist()
        phones: list[Phone] = []
        frame = 0
        while frame < len(ids):
            token = ids[frame]
            end = frame
            while end + 1 < len(ids) and ids[end + 1] == token:  # CTC collapse: consecutive repeats
                end += 1
            if token != self._pad_id and token in self._symbols:
                phones.append(Phone(self._symbols[token], float(frame * FRAME_S + offset_s),
                                    float((end + 1) * FRAME_S + offset_s)))
            frame = end + 1
        return phones

    def phonemes(self, samples: np.ndarray) -> list[Phone]:
        bounds = chunk_bounds(samples)
        phones: list[Phone] = []
        for start, end in zip(bounds, bounds[1:]):
            if end - start >= SAMPLE_RATE // 10:  # under 0.1 s yields not even one phoneme
                phones += self._piece_phones(samples[start:end], start / SAMPLE_RATE)
        return phones


class Pronouncer:
    """Used by session and endpoints: audio phonemes and analysis with the espeak phonemizer."""

    def __init__(self, recognizer: PhonemeRecognizer, phonemizer: Phonemizer) -> None:
        self.recognizer = recognizer
        self.phonemizer = phonemizer

    def phonemes(self, samples: np.ndarray) -> list[Phone]:
        return self.recognizer.phonemes(samples)

    def analyze(self, phones: Sequence[Phone], words: Sequence[Word], catalog: Catalog, doubtful: Sequence[int],
                priority: Sequence[str] = (), allowed: AllowedCategories | None = None) -> TurnPronunciation:
        return analyze_turn(words, phones, catalog, self.phonemizer, doubtful, priority, allowed)

    def reanalyze(self, phones: Sequence[Phone], words: Sequence[Word], catalog: Catalog, changed: Collection[int],
                  priority: Sequence[str] = (), allowed: AllowedCategories | None = None
                  ) -> tuple[TurnPronunciation, list[WordVerdict]]:
        return reanalyze_turn(words, phones, catalog, self.phonemizer, changed, priority, allowed)

    def verify(self, analysis: TurnPronunciation, heard: str, meant: str, catalog: Catalog,
               covered: Collection[int] = ()) -> MisheardCheck:
        return verify_misheard(analysis, heard, meant, catalog, self.phonemizer, covered)

    def evaluate(self, target: str, words: Sequence[Word], phones: Sequence[Phone], catalog: Catalog,
                 sentence: str = "") -> WordResult:
        return evaluate_word(target, words, phones, catalog, self.phonemizer, sentence)


def load_pronouncer(settings: Settings, reference: Callable[[str], Sequence[str]] | None = None
                    ) -> tuple[Pronouncer | None, list[WarningSpec]]:
    """Phoneme model and espeak-ng; if they fail (even on CPU) the app starts without pronunciation and warns.
    `reference` is how Kokoro says each word (see `EspeakPhonemizer`)."""
    from app.voice.phones import EspeakPhonemizer

    try:
        phonemizer = EspeakPhonemizer(reference=reference)
        phonemizer.expected("test")  # espeak is lazy: without this check a missing espeak would fail on turn 1
        recognizer = Wav2Vec2Recognizer(device=settings.phoneme_device)
    except Exception as exc:
        log.warning("Pronunciation disabled: %s", exc)
        return None, [warning("voice.pronunciation_unavailable", reason=exc)]
    warnings = [recognizer.warning] if recognizer.warning else []
    return Pronouncer(recognizer, phonemizer), warnings
