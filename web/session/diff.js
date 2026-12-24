// What the learner changed when correcting their turn, compared with what Whisper wrote. Pure (no DOM, no imports):
// `node --test tests/js/` tests it. It compares with the same rules as the server (app/coach/correction.py), for the
// editor: both always agree on whether there is any change, but the server uses difflib and this is an LCS, so with
// repeated words the preview may group the changes differently (the verdicts always use the server's).

const WORD_EDGES = /^[^\p{L}\p{N}_]+|[^\p{L}\p{N}_]+$/gu;

// Like the server's `word_key`: lower case and without the punctuation at either end.
export function wordKey(text) {
  return text.toLowerCase().replace(WORD_EDGES, "");
}

// The tokens with loose punctuation ("red .", an opening question mark before "hello") stuck to the previous word, or
// to the next one if it comes first: a token without a `wordKey` is not a word and does not enter the comparison. If
// there is no word at all, they stay as they are. Like the server's `_attach_punctuation`.
export function attachPunctuation(tokens) {
  if (!tokens.some((token) => wordKey(token))) return tokens;
  const joined = [];
  let leading = "";
  for (const token of tokens) {
    if (wordKey(token)) {
      joined.push(leading + token);
      leading = "";
    } else if (joined.length > 0) {
      joined[joined.length - 1] += token;
    } else {
      leading += token;
    }
  }
  return joined;
}

// The changes of the corrected text compared with Whisper's words (`heardTexts`), word by word by `wordKey`: changing
// only capitals or punctuation is not a change (the text's loose punctuation sticks to its neighbour, and Whisper's
// words without a `wordKey`, such as "—", do not enter). Each run of different words is one change, with its
// positions (end exclusive) in Whisper's words and in the corrected ones (with the punctuation already attached) and
// its words joined with spaces ("" if they were added or removed). An added word goes right before the next Whisper
// word that counts, as on the server.
export function transcriptChanges(heardTexts, text) {
  const tokens = attachPunctuation(text.split(/\s+/).filter(Boolean));
  let kept = heardTexts.flatMap((word, index) => (wordKey(word) ? [index] : []));
  if (kept.length === 0) kept = heardTexts.map((_, index) => index);
  const heard = kept.map((index) => wordKey(heardTexts[index]));
  const meant = tokens.map(wordKey);
  // What matches at the start and at the end is always in the longest common subsequence: so the table only covers
  // the stretch that changed (while typing, almost always one word).
  let first = 0;
  while (first < heard.length && first < meant.length && heard[first] === meant[first]) first += 1;
  let last = 0;
  while (last < heard.length - first && last < meant.length - first
    && heard[heard.length - 1 - last] === meant[meant.length - 1 - last]) last += 1;
  const n = heard.length - first - last;
  const m = meant.length - first - last;
  // lcs[i * (m + 1) + j]: the longest common subsequence of heard[first + i..] and meant[first + j..] (without the
  // common end).
  const lcs = new Uint16Array((n + 1) * (m + 1));
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) {
      lcs[i * (m + 1) + j] = heard[first + i] === meant[first + j]
        ? lcs[(i + 1) * (m + 1) + j + 1] + 1
        : Math.max(lcs[(i + 1) * (m + 1) + j], lcs[i * (m + 1) + j + 1]);
    }
  }
  const changes = [];
  // heardStart and heardEnd come in as positions among the words that count (`kept`) and go out among Whisper's.
  const addChange = (heardStart, heardEnd, meantStart, meantEnd) => {
    if (heardStart === heardEnd && meantStart === meantEnd) return;
    const at = heardStart < kept.length ? kept[heardStart] : heardTexts.length;
    changes.push({
      heardStart: at,
      heardEnd: heardEnd > heardStart ? kept[heardEnd - 1] + 1 : at,
      meantStart,
      meantEnd,
      heard: kept.slice(heardStart, heardEnd).map((index) => heardTexts[index]).join(" "),
      meant: tokens.slice(meantStart, meantEnd).join(" "),
    });
  };
  let i = 0;
  let j = 0;
  let gapI = 0; // where the current run of different words starts
  let gapJ = 0;
  while (i < n && j < m) {
    if (heard[first + i] === meant[first + j]) {
      addChange(first + gapI, first + i, first + gapJ, first + j);
      i += 1;
      j += 1;
      gapI = i;
      gapJ = j;
    } else if (lcs[(i + 1) * (m + 1) + j] >= lcs[i * (m + 1) + j + 1]) {
      i += 1;
    } else {
      j += 1;
    }
  }
  addChange(first + gapI, first + n, first + gapJ, first + m);
  return changes;
}

// The time window of a change in the recording: that of the Whisper words that change or, if the learner added words
// where Whisper wrote nothing, the gap between the previous and the next one (as the server does).
export function changeWindow(words, { heardStart, heardEnd }) {
  if (heardEnd > heardStart) return { start: words[heardStart].start, end: words[heardEnd - 1].end };
  const start = heardStart > 0 ? words[heardStart - 1].end : 0;
  const end = heardStart < words.length ? Math.max(words[heardStart].start, start) : start;
  return { start, end };
}
