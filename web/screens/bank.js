// The stories tab, right column: the story bank (list, new story, review and approve).
import { t } from "../i18n.js";
import { $, el, notInitialized, showStatus, fetchJson, postJson, sendJson } from "../ui.js";
import { button, iconButton } from "../components/button.js";
import { card } from "../components/card.js";
import { CHECKBOX } from "../components/classes.js";
import { field, select, textArea, textInput } from "../components/field.js";
import { levelBar } from "../components/level-bar.js";
import { tag } from "../components/tag.js";
import { buttonRow, CARD_TITLE, HEADING, NOTE, ROW, SECTION, SECTION_TITLE, TAGS } from "./frame.js";
import { storiesColumn } from "./stories-parts.js";

const TITLE_FALLBACK_CHARS = 60;
const SENTENCE_SPLIT = /(?<=[.!?])\s+/;
const MAX_REJECTED = 30;

// Every class is written out whole (Tailwind finds them by scanning this file; the screens' frame is in frame.js and
// the stories column in stories-parts.js).
// The editor's controls sit in a fieldset (disabling it disables everything inside), which draws nothing itself.
const FIELDSET = "m-0 flex min-w-0 flex-col gap-4 border-0 p-0";
// A sentence of the English version: a block on the page's tone, with its mark.
const SENTENCE_ROW = "flex min-w-0 flex-wrap items-center gap-x-3 rounded-[10px] bg-bg px-3 py-1";
const SENTENCE = "m-0 min-w-0 flex-[1_1_14rem] py-2 text-base text-text wrap-anywhere";
// The «I didn't do this» mark: like CHECK_ROW (components/classes.js), smaller and muted, since it sits beside the text
// it marks.
const MARK_ROW = "flex min-h-11 shrink-0 cursor-pointer items-center gap-2 text-sm text-muted";
// How much of a row each input of the draft takes; the row wraps when they do not fit.
const WIDE_INPUT = "flex-[2_1_14rem]";
const NARROW_INPUT = "flex-[1_1_8rem]";

// The tone of a story's status tag.
const STATUS_TONES = { draft: "neutral", review: "accent", approved: "ok" };

const state = {
  stories: [],
  categories: [],
  loads: 0,
  busy: false, // a request in progress: nothing in the column can be touched
  ed: null, // the open editor: { mode, story, fs, status, refreshProjects? }
  startStoryPractice: notInitialized("initBank"),
  getProjects: () => [],
};

// Appends the bank column to `parent` (the layout of the stories tab).
export function mountBank(parent) {
  const missing = el("p", NOTE);
  missing.id = "story-missing";
  const editor = el("div", "hidden");
  editor.id = "story-editor";
  const status = el("p", "hint hidden");
  status.id = "stories-status";
  const list = el("div", "flex min-w-0 flex-col gap-3");
  list.id = "story-list";
  const column = storiesColumn(t("bank.title"),
    button({ label: t("bank.new_story"), variant: "primary", id: "story-new-btn" }));
  column.id = "bank-col";
  column.append(missing, editor, status, list);
  parent.append(column);
}

export function initBank({ startStoryPractice, getProjects }) {
  state.startStoryPractice = startStoryPractice;
  state.getProjects = getProjects;
  $("story-new-btn").addEventListener("click", () => {
    if (!state.busy) openTell(null);
  });
}

// The projects changed: the selector of step 1 reads them again without losing the choice.
export function projectsChanged() {
  state.ed?.refreshProjects?.();
}

export async function loadBank() {
  const load = ++state.loads;
  let data;
  try {
    data = await fetchJson("/api/stories");
  } catch (err) {
    if (load === state.loads) {
      showStatus($("stories-status"), t("bank.load_failed", { message: err.message }), "hint error");
    }
    return;
  }
  if (load !== state.loads) return;
  showStatus($("stories-status"), "");
  state.stories = data.stories;
  state.categories = data.categories;
  renderMissing();
  renderList();
}

// ---------- List ----------

function storyTitle(story) {
  if (story.title) return story.title;
  const telling = story.telling.trim();
  return telling.length > TITLE_FALLBACK_CHARS ? `${telling.slice(0, TITLE_FALLBACK_CHARS)}…` : telling || t("bank.untitled");
}

function statusText(story) {
  if (story.status === "approved") {
    return story.ready ? t("bank.status_ready") : t("bank.status_practicing", { level: story.level });
  }
  if (story.status === "draft") return t("bank.status_draft");
  if (story.status === "review") return t("bank.status_review");
  return story.status;
}

function renderMissing() {
  const missing = state.categories.filter((c) => !c.covered).map((c) => c.label);
  $("story-missing").textContent = missing.length
    ? t("bank.missing", { categories: missing.join(", ") })
    : t("bank.all_covered");
}

function renderList() {
  $("story-new-btn").disabled = state.busy;
  const list = $("story-list");
  if (!state.stories.length) {
    list.replaceChildren(el("p", NOTE, t("bank.no_stories")));
    return;
  }
  list.replaceChildren(...state.stories.map(storyItem));
}

// A story's card: its title, its tags (category, project, status), its level once approved, and its actions.
function storyItem(story) {
  const item = card();
  const tags = el("div", TAGS);
  tags.append(tag(story.category_label));
  if (story.project_name) tags.append(tag(story.project_name));
  tags.append(tag(statusText(story), STATUS_TONES[story.status] ?? "neutral"));
  item.append(el("h3", CARD_TITLE, storyTitle(story)), tags);
  if (story.status === "approved") item.append(levelBar(story.level).node);

  const row = buttonRow(button({ label: t("bank.open"), onClick: () => openStory(story) }));
  if (story.status === "approved") {
    row.append(button({ label: t("bank.practice"), icon: "mic", onClick: () => state.startStoryPractice(story.id) }));
  }
  row.append(button({ label: t("bank.remove"), variant: "danger", onClick: () => removeStory(story) }));
  for (const action of row.querySelectorAll("button")) action.disabled = state.busy;
  item.append(row);
  return item;
}

async function removeStory(story) {
  if (state.busy) return;
  if (!confirm(t("bank.confirm_remove", { title: storyTitle(story) }))) return;
  try {
    await sendJson(`/api/stories/${story.id}`, "DELETE");
  } catch (err) {
    showStatus($("stories-status"), t("bank.remove_failed", { message: err.message }), "hint error");
    return;
  }
  showStatus($("stories-status"), "");
  if (state.ed?.story?.id === story.id) closeEditor();
  await loadBank();
}

function openStory(story) {
  if (state.busy) return;
  if (story.status === "draft" || !story.draft) {
    if (story.clarifications.length) openQuestions(story);
    else openTell(story);
  } else {
    openReview(story);
  }
}

// ---------- Editor: the common frame ----------

function closeEditor() {
  state.ed = null;
  const box = $("story-editor");
  box.classList.add("hidden");
  box.replaceChildren();
}

// Opens the editor on its own card, with a fieldset (disabling it disables everything inside) and a status line.
function openEditor(mode, story, title) {
  const box = $("story-editor");
  const fs = el("fieldset", FIELDSET);
  const status = el("p", "error hidden");
  const ed = { mode, story, fs, status };
  state.ed = ed;
  const wrap = card();
  wrap.classList.add("ring-2", "ring-accent"); // an accent outline: it stands out from the story cards under it
  wrap.append(el("h3", HEADING, title), fs, status);
  box.replaceChildren(wrap);
  box.classList.remove("hidden");
  box.scrollIntoView({ block: "nearest" });
  return ed;
}

function updateStory(story) {
  const index = state.stories.findIndex((s) => s.id === story.id);
  if (index >= 0) state.stories[index] = story;
  else state.stories.unshift(story);
}

// One request at a time in the whole column. Returns its result, or null if it failed (the reason shows in the editor).
async function run(ed, working, request) {
  if (state.busy) return null;
  state.busy = true;
  ed.fs.disabled = true;
  renderList();
  showStatus(ed.status, working ?? "", "hint");
  try {
    const result = await request();
    if (state.ed === ed) showStatus(ed.status, "");
    return result;
  } catch (err) {
    if (state.ed === ed) showStatus(ed.status, err.message);
    return null;
  } finally {
    state.busy = false;
    ed.fs.disabled = false;
    renderList();
  }
}

// An input of a row of the draft, with its value and width. It has no visible label (the heading of its part says
// what the rows are): `name`, with the row's number, is its accessible name.
function rowInput({ value, maxLength, placeholder, name, width }) {
  const input = textInput({ maxLength, placeholder });
  input.value = value;
  input.setAttribute("aria-label", name);
  input.classList.add(width === "narrow" ? NARROW_INPUT : WIDE_INPUT);
  return input;
}

// ---------- Step 1: telling it ----------

function openTell(story) {
  const ed = openEditor("tell", story, story ? t("bank.your_telling") : t("bank.new_story_title"));
  const category = select({ id: "story-category" });
  for (const c of state.categories) {
    const option = el("option", "", c.label);
    option.value = c.id;
    category.appendChild(option);
  }
  if (story) category.value = story.category;
  const project = select({ id: "story-project" });
  ed.refreshProjects = () => {
    // The project it already has is always listed, even if it is no longer used in stories: otherwise "Next" would
    // unlink it and the story would lose the protection of its private names.
    const currentId = ed.story?.project_id ?? null;
    const previous = project.value || (currentId != null ? String(currentId) : "");
    const none = el("option", "", t("bank.no_project"));
    none.value = "";
    project.replaceChildren(none);
    for (const p of state.getProjects().filter((p) => p.use_in_stories || p.id === currentId)) {
      const option = el("option", "", p.use_in_stories ? p.name : t("bank.project_unused", { name: p.name }));
      option.value = String(p.id);
      project.appendChild(option);
    }
    project.value = [...project.options].some((o) => o.value === previous) ? previous : "";
  };
  ed.refreshProjects();
  const telling = textArea({ id: "story-telling", rows: 10 });
  telling.value = story?.telling ?? "";
  telling.maxLength = 20000;

  const next = button({ label: t("bank.next"), onClick: async () => {
    const text = telling.value.trim();
    if (!text) {
      showStatus(ed.status, t("bank.telling_required"));
      return;
    }
    const projectId = project.value ? Number(project.value) : null;
    const saved = await run(ed, t("bank.working"), async () => {
      let current = ed.story;
      if (!current) {
        current = await postJson("/api/stories", { category: category.value, project_id: projectId, telling: text });
      } else {
        current = await sendJson(`/api/stories/${current.id}`, "PUT", {
          title: current.title, category: category.value, project_id: projectId, telling: text, draft: null,
        });
      }
      ed.story = current;
      updateStory(current);
      return postJson(`/api/stories/${current.id}/questions`, {});
    });
    if (!saved) {
      if (ed.story) {
        next.textContent = t("bank.retry"); // the story exists already: the questions are tried again
        await loadBank();
      }
      return;
    }
    updateStory(saved);
    renderList();
    openQuestions(saved);
  } });
  const cancel = button({ label: t("bank.cancel"), variant: "ghost", onClick: closeEditor });
  ed.fs.append(
    field({ label: t("bank.category"), control: category }),
    field({ label: t("bank.project"), control: project }),
    field({ label: t("bank.telling"), control: telling }),
    buttonRow(next, cancel),
  );
  telling.focus();
}

// ---------- Step 2: the questions of Claude ----------

function openQuestions(story) {
  const ed = openEditor("questions", story, t("bank.questions_title"));
  const areas = story.clarifications.map((c, i) => {
    // This id only ties the question (the label) to its answer (label.htmlFor): nothing looks it up.
    const area = textArea({ id: `story-answer-${i}`, rows: 3 });
    area.value = c.answer ?? "";
    const dontKnow = button({ label: t("bank.dont_know"), variant: "ghost", size: "sm", onClick: () => {
      area.value = t("bank.dont_know_answer");
    } });
    const group = el("div", SECTION);
    group.append(field({ label: c.question, control: area }), buttonRow(dontKnow));
    ed.fs.append(group);
    return area;
  });
  const go = button({ label: t("bank.prepare_draft"), onClick: async () => {
    const answers = areas.map((a) => a.value.trim());
    if (answers.some((a) => !a)) {
      showStatus(ed.status, t("bank.answers_required"));
      return;
    }
    const drafted = await run(ed, t("bank.working"), () => postJson(`/api/stories/${story.id}/draft`, { answers }));
    if (!drafted) {
      go.textContent = t("bank.retry");
      return;
    }
    updateStory(drafted);
    await loadBank();
    openReview(drafted);
  } });
  const back = button({ label: t("bank.back_to_telling"), variant: "ghost", onClick: () => openTell(story) });
  const cancel = button({ label: t("bank.close"), variant: "ghost", onClick: closeEditor });
  ed.fs.append(buttonRow(go, back, cancel));
}

// ---------- Step 3: review and approve ----------

function cloneDraft(draft) {
  return {
    title: draft.title ?? "",
    summary: draft.summary ?? "",
    key_points: draft.key_points.map((k) => ({ text: k.text, cue: k.cue })),
    english: draft.english,
    terms: draft.terms.map((entry) => ({ term: entry.term, meaning: entry.meaning })),
    next_steps: [...draft.next_steps],
    questions: [...draft.questions],
  };
}

function markBox(marks, key, onChange) {
  const label = el("label", MARK_ROW);
  const box = el("input", CHECKBOX);
  box.type = "checkbox";
  box.checked = marks.has(key);
  box.addEventListener("change", () => {
    if (box.checked) marks.add(key);
    else marks.delete(key);
    onChange();
  });
  label.append(box, document.createTextNode(t("bank.not_mine")));
  return label;
}

// A part of the draft: its heading, then its rows.
function draftSection(title, ...rows) {
  const section = el("div", SECTION);
  section.append(el("h4", SECTION_TITLE, title), ...rows);
  return section;
}

function openReview(story) {
  const heading = story.status === "approved" ? t("bank.approved_title") : t("bank.review_title");
  const ed = openEditor("review", story, heading);
  const draft = cloneDraft(story.draft);
  const marks = { summary: new Set(), key: new Set(), sentence: new Set(), next: new Set() };
  let editingEnglish = false;
  const body = el("div", "flex min-w-0 flex-col gap-5");

  const title = textInput({ id: "story-title", maxLength: 200 });
  title.value = story.title || draft.title;

  const sentencesOf = () => draft.english.split(SENTENCE_SPLIT).filter(Boolean);
  const rejectedTexts = () => {
    const sentences = sentencesOf();
    const sorted = (set) => [...set].sort((a, b) => a - b);
    return [
      ...(marks.summary.size ? [draft.summary] : []),
      ...sorted(marks.key).map((i) => draft.key_points[i]?.text),
      ...(editingEnglish ? [] : sorted(marks.sentence).map((i) => sentences[i])),
      ...sorted(marks.next).map((i) => draft.next_steps[i]),
    ].map((text) => (text ?? "").trim()).filter(Boolean).slice(0, MAX_REJECTED);
  };

  const paint = () => {
    const parts = [];
    const mark = (set, key) => markBox(set, key, refreshRedo);
    // The line the interviewers receive: it is read, corrected and can be marked too.
    const summary = textArea({ id: "story-summary", rows: 2 });
    summary.value = draft.summary;
    summary.maxLength = 500;
    summary.addEventListener("input", () => { draft.summary = summary.value; });
    const summaryPart = el("div", "flex min-w-0 flex-col gap-1");
    summaryPart.append(field({ label: t("bank.summary"), control: summary }), mark(marks.summary, 0));
    parts.push(summaryPart);

    parts.push(draftSection(t("bank.key_points"), ...draft.key_points.map((point, i) => {
      const text = rowInput({ value: point.text, maxLength: 500, name: t("bank.key_point_n", { n: i + 1 }) });
      text.addEventListener("input", () => { point.text = text.value; });
      const cue = rowInput({ value: point.cue, maxLength: 100, placeholder: t("bank.cue_placeholder"),
        name: t("bank.cue_n", { n: i + 1 }), width: "narrow" });
      cue.addEventListener("input", () => { point.cue = cue.value; });
      const row = el("div", ROW);
      row.append(text, cue, mark(marks.key, i));
      return row;
    })));

    if (editingEnglish) {
      const area = textArea({ rows: 8 });
      area.value = draft.english;
      area.setAttribute("aria-label", t("bank.english"));
      area.addEventListener("input", () => { draft.english = area.value; });
      const done = button({ label: t("bank.done"), size: "sm", onClick: () => {
        draft.english = area.value.trim();
        marks.sentence.clear();
        editingEnglish = false;
        paint();
      } });
      parts.push(draftSection(t("bank.english"), area, buttonRow(done)));
    } else {
      const sentences = sentencesOf().map((sentence, i) => {
        const row = el("div", SENTENCE_ROW);
        row.append(el("p", SENTENCE, sentence), mark(marks.sentence, i));
        return row;
      });
      const edit = button({ label: t("bank.edit_text"), variant: "ghost", size: "sm", onClick: () => {
        marks.sentence.clear();
        editingEnglish = true;
        paint();
      } });
      parts.push(draftSection(t("bank.english"), ...sentences, buttonRow(edit)));
    }

    const terms = draft.terms.map((entry, i) => {
      const term = rowInput({ value: entry.term, maxLength: 100, placeholder: t("bank.term_placeholder"),
        name: t("bank.term_n", { n: i + 1 }), width: "narrow" });
      term.addEventListener("input", () => { entry.term = term.value; });
      const meaning = rowInput({ value: entry.meaning, maxLength: 300, placeholder: t("bank.meaning_placeholder"),
        name: t("bank.meaning_n", { n: i + 1 }) });
      meaning.addEventListener("input", () => { entry.meaning = meaning.value; });
      const remove = iconButton({ icon: "x", label: t("bank.remove_term_n", { n: i + 1 }), variant: "ghost",
        onClick: () => {
          draft.terms.splice(i, 1);
          paint();
        } });
      const row = el("div", ROW);
      row.append(term, meaning, remove);
      return row;
    });
    const addTerm = button({ label: t("bank.add_term"), size: "sm", onClick: () => {
      draft.terms.push({ term: "", meaning: "" });
      paint();
    } });
    parts.push(draftSection(t("bank.terms"), ...terms, buttonRow(addTerm)));

    parts.push(draftSection(t("bank.next_steps"), ...draft.next_steps.map((step, i) => {
      const input = rowInput({ value: step, maxLength: 500, name: t("bank.next_step_n", { n: i + 1 }) });
      input.addEventListener("input", () => { draft.next_steps[i] = input.value; });
      const row = el("div", ROW);
      row.append(input, mark(marks.next, i));
      return row;
    })));

    const questions = draft.questions.map((q, i) => {
      const input = rowInput({ value: q, maxLength: 300, name: t("bank.question_n", { n: i + 1 }) });
      input.addEventListener("input", () => { draft.questions[i] = input.value; });
      const remove = iconButton({ icon: "x", label: t("bank.remove_question_n", { n: i + 1 }), variant: "ghost",
        onClick: () => {
          draft.questions.splice(i, 1);
          paint();
        } });
      const row = el("div", ROW);
      row.append(input, remove);
      return row;
    });
    const addQuestion = button({ label: t("bank.add_question"), size: "sm", onClick: () => {
      draft.questions.push("");
      paint();
    } });
    parts.push(draftSection(t("bank.questions"), ...questions, buttonRow(addQuestion)));
    body.replaceChildren(...parts);
    refreshRedo();
  };

  // What is saved: the edited draft, without empty rows.
  const draftToSave = () => ({
    ...draft,
    title: title.value.trim(),
    summary: draft.summary.trim(),
    key_points: draft.key_points.filter((k) => k.text.trim()),
    english: draft.english.trim(),
    terms: draft.terms.filter((entry) => entry.term.trim()),
    next_steps: draft.next_steps.map((s) => s.trim()).filter(Boolean),
    questions: draft.questions.map((q) => q.trim()).filter(Boolean),
  });
  // Always with an explicit project_id: otherwise the server unlinks the project and its protection of names.
  const save = () => {
    const toSave = draftToSave();
    return sendJson(`/api/stories/${story.id}`, "PUT", {
      title: toSave.title, category: story.category, project_id: story.project_id ?? null,
      telling: story.telling, draft: toSave,
    });
  };
  const finish = async (saved) => {
    if (!saved) return;
    updateStory(saved);
    await loadBank();
    openReview(saved);
  };

  const saveBtn = button({ label: t("bank.save_changes"), onClick: async () => {
    await finish(await run(ed, t("bank.saving"), save));
  } });
  const redoBtn = button({ label: t("bank.redo"), onClick: async () => {
    const rejected = rejectedTexts();
    if (!rejected.length) return;
    if (!confirm(t("bank.confirm_redo"))) return;
    const redone = await run(ed, t("bank.working"), async () => {
      await save(); // the hand edits are saved first: Claude redoes it from the saved draft
      return postJson(`/api/stories/${story.id}/redo`, { rejected });
    });
    await finish(redone);
  } });
  function refreshRedo() {
    redoBtn.disabled = rejectedTexts().length === 0;
  }

  const row = buttonRow(saveBtn, redoBtn);
  if (story.status === "review") {
    row.append(button({ label: t("bank.approve"), icon: "check", onClick: async () => {
      const approved = await run(ed, t("bank.approving"), async () => {
        await save();
        return postJson(`/api/stories/${story.id}/approve`, {});
      });
      await finish(approved);
    } }));
  }
  if (story.status === "approved") {
    row.append(button({ label: t("bank.practice"), icon: "mic", onClick: () => state.startStoryPractice(story.id) }));
  }
  row.append(button({ label: t("bank.close"), variant: "ghost", onClick: closeEditor }));

  ed.fs.append(field({ label: t("bank.title_field"), control: title }), body, row);
  paint();
}
