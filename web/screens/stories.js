// The stories tab: projects with their sources and facts (left column). The bank (right column) lives in bank.js.
import { t } from "../i18n.js";
import { $, el, notInitialized, showStatus, fetchJson, postJson, sendJson } from "../ui.js";
import { button } from "../components/button.js";
import { card } from "../components/card.js";
import { CHECK_ROW, CHECKBOX } from "../components/classes.js";
import { field, select, textArea, textInput } from "../components/field.js";
import { tag } from "../components/tag.js";
import { initBank, loadBank, mountBank, projectsChanged } from "./bank.js";
import { buttonRow, CARD_HEAD, CARD_TITLE, FAILURE, NOTE, ROW, SECTION, SECTION_TITLE, TAGS, TEXT } from "./frame.js";
import { storiesColumn } from "./stories-parts.js";

const SUMMARY_PREVIEW_CHARS = 140;

// Every class is written out whole (Tailwind finds them by scanning this file; the screens' frame is in frame.js and
// the stories column in stories-parts.js). When wide, the projects and the bank side by side; below that, one column
// with the projects first.
const LAYOUT = "grid min-w-0 grid-cols-1 items-start gap-x-6 gap-y-8 lg:grid-cols-2";
// What a project's card holds, a little apart (the card's own gap is for tighter content).
const CARD_BODY = "flex min-w-0 flex-col gap-4";
// A source or a fact: a block on the page's tone inside the card (its form, when it is edited, sits on the card).
const ITEM = "flex min-w-0 flex-col gap-2 rounded-[10px] bg-bg p-3";

// How a project was built: the value of the API and its label.
function builtWithOptions() {
  return [
    ["by_hand", t("stories.built_by_hand")],
    ["claude_code", t("stories.built_claude_code")],
    ["vibe_coding", t("stories.built_vibe_coding")],
  ];
}

// The kinds of source in the "+ source" form: the value of the API and its label.
function sourceKindOptions() {
  return [
    ["github", t("stories.source_github")],
    ["folder", t("stories.source_folder")],
    ["summary", t("stories.source_summary")],
  ];
}

// The short tag of a source's kind (an unknown kind shows as it comes).
function sourceKindTag(kind) {
  if (kind === "github") return t("stories.tag_github");
  if (kind === "folder") return t("stories.tag_folder");
  if (kind === "summary") return t("stories.tag_summary");
  return kind;
}

const state = {
  projects: [],
  loads: 0, // number of the latest load: a late answer never overwrites a newer one
  editingId: null, // project whose form is open (null: none; "new": a new one)
  views: new Map(), // per project: { addingSource, addingFact, editingFact, reading, busy, status, statusKind, errors }
  startStoryPractice: notInitialized("initStoriesTab"),
};

// Builds the tab: the projects column, then the bank column (mountBank).
export function mountStories(panel) {
  const form = el("div", "hidden");
  form.id = "project-form";
  const status = el("p", "hint hidden");
  status.id = "projects-status";
  const list = el("div", "flex min-w-0 flex-col gap-3");
  list.id = "project-list";
  const column = storiesColumn(t("stories.projects"),
    button({ label: t("stories.add_project"), variant: "primary", id: "project-add-btn" }));
  column.id = "projects-col";
  column.append(form, status, list);
  const layout = el("div", LAYOUT);
  layout.append(column);
  mountBank(layout);
  panel.append(layout);
}

export function initStoriesTab({ startStoryPractice }) {
  state.startStoryPractice = startStoryPractice;
  initBank({ startStoryPractice, getProjects: () => state.projects });
  $("project-add-btn").addEventListener("click", () => {
    state.editingId = state.editingId === "new" ? null : "new";
    renderProjectForm();
  });
}

export async function loadStoriesTab() {
  loadBank();
  const load = ++state.loads;
  let projects;
  try {
    projects = await fetchJson("/api/projects");
  } catch (err) {
    if (load === state.loads) {
      showStatus($("projects-status"), t("stories.load_failed", { message: err.message }), "hint error");
    }
    return;
  }
  if (load !== state.loads) return;
  showStatus($("projects-status"), "");
  state.projects = projects;
  renderProjects();
  renderProjectForm();
  projectsChanged();
}

function viewOf(projectId) {
  if (!state.views.has(projectId)) state.views.set(projectId, { errors: [], status: "", statusKind: "error" });
  return state.views.get(projectId);
}

// Replaces the project in the local list and repaints (every answer of the API carries the whole project).
function applyProject(project) {
  const index = state.projects.findIndex((p) => p.id === project.id);
  if (index >= 0) state.projects[index] = project;
  else state.projects.push(project);
  renderProjects();
  projectsChanged();
}

function renderProjects() {
  const list = $("project-list");
  if (!state.projects.length) {
    list.replaceChildren(el("p", NOTE, t("stories.no_projects")));
    return;
  }
  list.replaceChildren(...state.projects.map(projectItem));
}

function preview(text) {
  return text.length > SUMMARY_PREVIEW_CHARS ? `${text.slice(0, SUMMARY_PREVIEW_CHARS)}…` : text;
}

function fillOptions(node, options) {
  for (const [value, label] of options) {
    const option = el("option", "", label);
    option.value = value;
    node.appendChild(option);
  }
}

// The form of a new project or of the one being edited, on its own card at the top of the column.
function renderProjectForm() {
  const box = $("project-form");
  const project = state.editingId === "new" ? null : state.projects.find((p) => p.id === state.editingId);
  if (state.editingId === null || (state.editingId !== "new" && !project)) {
    state.editingId = null;
    box.classList.add("hidden");
    box.replaceChildren();
    return;
  }
  const name = textInput({ id: "project-name", maxLength: 200 });
  name.value = project?.name ?? "";
  const stack = textInput({ id: "project-stack", placeholder: t("stories.stack_placeholder") });
  stack.value = project?.stack ?? "";
  const built = select({ id: "project-built-with" });
  fillOptions(built, builtWithOptions());
  built.value = project?.built_with ?? "by_hand";
  const contribution = textArea({ id: "project-contribution", rows: 3 });
  contribution.value = project?.contribution ?? "";
  const use = el("input", CHECKBOX);
  use.type = "checkbox";
  use.checked = project ? project.use_in_stories : true;
  const useLabel = el("label", CHECK_ROW);
  useLabel.append(use, document.createTextNode(t("stories.use_in_stories")));
  const privateNames = textInput({ id: "project-private-names", placeholder: t("stories.private_names_placeholder") });
  privateNames.value = (project?.private_names ?? []).join(", ");
  const status = el("p", "error hidden");
  const save = button({ label: t("stories.save_project") });
  const cancel = button({ label: t("stories.cancel"), variant: "ghost", onClick: () => {
    state.editingId = null;
    renderProjectForm();
  } });
  save.addEventListener("click", async () => {
    const body = {
      name: name.value.trim(),
      stack: stack.value.trim(),
      built_with: built.value,
      contribution: contribution.value.trim(),
      use_in_stories: use.checked,
      private_names: privateNames.value.split(",").map((n) => n.trim()).filter(Boolean),
    };
    if (!body.name) {
      showStatus(status, t("stories.name_required"));
      return;
    }
    save.disabled = cancel.disabled = true;
    showStatus(status, "");
    try {
      const saved = project
        ? await sendJson(`/api/projects/${project.id}`, "PUT", body)
        : await postJson("/api/projects", body);
      state.editingId = null;
      renderProjectForm();
      applyProject(saved);
    } catch (err) {
      showStatus(status, err.message);
      save.disabled = cancel.disabled = false;
    }
  });
  const form = card();
  form.append(
    field({ label: t("stories.name"), control: name }),
    field({ label: t("stories.stack"), control: stack }),
    field({ label: t("stories.built_with"), control: built }),
    field({ label: t("stories.contribution"), control: contribution }),
    useLabel,
    field({ label: t("stories.private_names"), control: privateNames }),
    buttonRow(save, cancel),
    status,
  );
  box.replaceChildren(form);
  box.classList.remove("hidden");
}

// A project's card: its name and tags, its sources, its facts and its own actions, with its status line last.
function projectItem(project) {
  const view = viewOf(project.id);
  const item = card();
  const body = el("div", CARD_BODY);
  item.append(body);

  const head = el("div", `${CARD_HEAD} items-start`);
  const tags = el("div", TAGS);
  tags.append(tag(project.built_with_label, "accent"));
  if (!project.use_in_stories) tags.append(tag(t("stories.not_used")));
  head.append(el("h3", CARD_TITLE, project.name), tags);
  const intro = el("div", "flex min-w-0 flex-col gap-1");
  intro.append(head);
  if (project.stack) intro.append(el("p", NOTE, project.stack));
  if (project.contribution) intro.append(el("p", TEXT, project.contribution));
  body.append(intro);

  const status = el("p", "error hidden");
  showStatus(status, view.status, view.statusKind);
  const setProjectStatus = (text, kind = "error") => {
    view.status = text;
    view.statusKind = kind;
    showStatus(status, text, kind);
  };
  // One request at a time per project. Returns its result, or null if it failed (the reason shows in the status).
  const run = async (request) => {
    if (view.busy || view.reading) return null;
    view.busy = true;
    setProjectStatus("");
    try {
      return await request();
    } catch (err) {
      setProjectStatus(err.message);
      return null;
    } finally {
      view.busy = false;
    }
  };
  const ctx = { project, view, run, setProjectStatus };

  body.append(sourcesSection(ctx));

  const proposed = project.facts.filter((f) => f.status === "proposed");
  const approved = project.facts.filter((f) => f.status === "approved");
  if (proposed.length) {
    const section = el("div", SECTION);
    section.append(el("h4", SECTION_TITLE, t("stories.proposed_facts")), ...proposed.map((fact) => factItem(ctx, fact)));
    body.append(section);
  }
  const facts = el("div", SECTION);
  facts.append(el("h4", SECTION_TITLE, t("stories.approved_facts")));
  if (!approved.length) facts.append(el("p", NOTE, t("stories.no_facts")));
  facts.append(...approved.map((fact) => factItem(ctx, fact)), addFactBlock(ctx));
  body.append(facts);

  const actions = buttonRow(
    button({ label: t("stories.edit_project"), variant: "ghost", onClick: () => {
      state.editingId = project.id;
      renderProjectForm();
      $("project-form").scrollIntoView({ block: "nearest" });
    } }),
    button({ label: t("stories.remove_project"), variant: "danger", onClick: async () => {
      if (!confirm(t("stories.confirm_remove_project", { name: project.name }))) return;
      const done = await run(async () => {
        await sendJson(`/api/projects/${project.id}`, "DELETE");
        return true;
      });
      if (!done) return;
      state.projects = state.projects.filter((p) => p.id !== project.id);
      state.views.delete(project.id);
      renderProjects();
      renderProjectForm();
      projectsChanged();
      loadBank(); // its stories are left without a project
    } }),
  );
  body.append(actions, status);
  return item;
}

// The sources: one block each, then the form of a new one (or its button) and «Read sources».
function sourcesSection(ctx) {
  const { project, view } = ctx;
  const section = el("div", SECTION);
  section.append(el("h4", SECTION_TITLE, t("stories.sources")));
  if (!project.sources.length) section.append(el("p", NOTE, t("stories.no_sources")));
  for (const source of project.sources) section.append(sourceItem(ctx, source));
  const actions = el("div", ROW);
  if (view.addingSource) {
    section.append(sourceForm(ctx));
  } else {
    actions.append(button({ label: t("stories.add_source"), onClick: () => {
      view.addingSource = true;
      renderProjects();
    } }));
  }
  actions.append(readButton(ctx));
  section.append(actions);
  return section;
}

function sourceItem({ project, view, run }, source) {
  const node = el("div", ITEM);
  const row = el("div", ROW);
  const shown = source.kind === "summary" ? preview(source.summary) : source.location;
  const remove = button({ label: t("stories.remove"), variant: "danger", size: "sm", onClick: async () => {
    const done = await run(async () => {
      await sendJson(`/api/projects/${project.id}/sources/${source.id}`, "DELETE");
      return true;
    });
    if (done) applyProject({ ...project, sources: project.sources.filter((s) => s.id !== source.id) });
  } });
  remove.classList.add("ml-auto");
  row.append(tag(sourceKindTag(source.kind)), el("span", "min-w-0 flex-[1_1_12rem] text-sm text-text wrap-anywhere", shown),
    remove);
  node.append(row);
  if (source.last_error) node.append(el("p", FAILURE, source.last_error));
  // An error of the last reading that is not saved in the source yet.
  for (const failed of view.errors) {
    if (failed.source_id === source.id && failed.message !== source.last_error) node.append(el("p", FAILURE, failed.message));
  }
  return node;
}

function sourceForm({ project, view, run }) {
  const form = el("div", "flex min-w-0 flex-col gap-3");
  // These ids only tie each label to its control (label.htmlFor): nothing looks them up.
  const kind = select({ id: `source-kind-${project.id}` });
  fillOptions(kind, sourceKindOptions());
  const location = textInput({ id: `source-location-${project.id}` });
  const summary = textArea({ id: `source-summary-${project.id}`, rows: 4, placeholder: t("stories.summary_placeholder") });
  const locationField = field({ label: t("stories.source_location"), control: location });
  const summaryField = field({ label: t("stories.tag_summary"), control: summary });
  const sync = () => {
    locationField.classList.toggle("hidden", kind.value === "summary");
    summaryField.classList.toggle("hidden", kind.value !== "summary");
    location.placeholder = kind.value === "github" ? t("stories.github_placeholder") : t("stories.folder_placeholder");
  };
  kind.addEventListener("change", sync);
  sync();
  const add = button({ label: t("stories.add_source_button"), onClick: async () => {
    const isSummary = kind.value === "summary";
    const body = { kind: kind.value, location: isSummary ? "" : location.value.trim(), summary: isSummary ? summary.value.trim() : "" };
    const updated = await run(() => postJson(`/api/projects/${project.id}/sources`, body));
    if (updated) {
      view.addingSource = false;
      applyProject(updated);
    }
  } });
  const cancel = button({ label: t("stories.cancel"), variant: "ghost", onClick: () => {
    view.addingSource = false;
    renderProjects();
  } });
  form.append(field({ label: t("stories.source_kind"), control: kind }), locationField, summaryField,
    buttonRow(add, cancel));
  return form;
}

function readButton({ project, view, setProjectStatus }) {
  const read = button({ label: t("stories.read_sources"), onClick: async () => {
    if (view.reading || view.busy) return;
    view.reading = true;
    view.errors = [];
    read.disabled = true;
    setProjectStatus(t("stories.reading"), "hint");
    try {
      const result = await postJson(`/api/projects/${project.id}/read`, {});
      view.reading = false;
      view.errors = result.errors ?? [];
      view.status = "";
      applyProject(result.project);
    } catch (err) {
      view.reading = false;
      view.status = err.message;
      view.statusKind = "error";
      renderProjects();
    }
  } });
  // If the project is repainted while it reads, the button stays disabled and the notice in sight.
  read.disabled = Boolean(view.reading) || !project.sources.length;
  return read;
}

// A fact with its tag (proposed or approved) and its actions; while it is edited, its input on the card.
function factItem({ project, view, run, setProjectStatus }, fact) {
  const save = (text, status) => run(() => sendJson(`/api/projects/${project.id}/facts/${fact.id}`, "PUT", { text, status }));
  if (view.editingFact === fact.id) {
    const node = el("div", SECTION);
    const input = textInput({ maxLength: 300 });
    input.setAttribute("aria-label", t("stories.fact_placeholder"));
    input.value = fact.text;
    const saveBtn = button({ label: t("stories.save"), size: "sm", onClick: async () => {
      const text = input.value.trim();
      if (!text) {
        setProjectStatus(t("stories.fact_empty"));
        return;
      }
      const updated = await save(text, fact.status);
      if (updated) {
        view.editingFact = null;
        applyProject(updated);
      }
    } });
    const cancel = button({ label: t("stories.cancel"), variant: "ghost", size: "sm", onClick: () => {
      view.editingFact = null;
      renderProjects();
    } });
    node.append(input, buttonRow(saveBtn, cancel));
    return node;
  }
  const proposed = fact.status === "proposed";
  const node = el("div", ITEM);
  const actions = el("div", "ml-auto flex flex-wrap items-center gap-2");
  if (proposed) {
    actions.append(button({ label: t("stories.approve"), size: "sm", onClick: async () => {
      const updated = await save(fact.text, "approved");
      if (updated) applyProject(updated);
    } }));
  }
  actions.append(
    button({ label: t("stories.edit"), variant: "ghost", size: "sm", onClick: () => {
      view.editingFact = fact.id;
      renderProjects();
    } }),
    button({ label: t("stories.delete"), variant: "danger", size: "sm", onClick: async () => {
      const done = await run(async () => {
        await sendJson(`/api/projects/${project.id}/facts/${fact.id}`, "DELETE");
        return true;
      });
      if (done) applyProject({ ...project, facts: project.facts.filter((f) => f.id !== fact.id) });
    } }),
  );
  const row = el("div", ROW);
  row.append(proposed ? tag(t("stories.fact_proposed"), "accent") : tag(t("stories.fact_approved"), "ok"), actions);
  node.append(el("p", TEXT, fact.text), row);
  return node;
}

function addFactBlock({ project, view, run }) {
  if (!view.addingFact) {
    const add = button({ label: t("stories.add_fact"), onClick: () => {
      view.addingFact = true;
      renderProjects();
    } });
    add.classList.add("self-start");
    return add;
  }
  const node = el("div", SECTION);
  const input = textInput({ maxLength: 300, placeholder: t("stories.fact_placeholder") });
  input.setAttribute("aria-label", t("stories.fact_placeholder"));
  const add = button({ label: t("stories.add"), onClick: async () => {
    const text = input.value.trim();
    if (!text) return;
    const updated = await run(() => postJson(`/api/projects/${project.id}/facts`, { text }));
    if (updated) {
      view.addingFact = false;
      applyProject(updated);
    }
  } });
  const cancel = button({ label: t("stories.cancel"), variant: "ghost", onClick: () => {
    view.addingFact = false;
    renderProjects();
  } });
  node.append(input, buttonRow(add, cancel));
  return node;
}
