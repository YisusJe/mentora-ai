// The companion's section in Profile: her standing (streak, mood, relationship, affection, conversations) and her
// memories of the user.
import { currentLocale, t } from "../i18n.js";
import { el, fetchJson, sendJson, showStatus } from "../ui.js";
import { button } from "../components/button.js";
import { affectionBar } from "../components/level-bar.js";
import { HEADING, NOTE, SECTION, SECTION_TITLE, TEXT } from "../screens/frame.js";
import { awayLine, relationLines, standingLine } from "./standing.js";

// Every class is written out whole (Tailwind finds them by scanning this file; the screens' frame is in
// screens/frame.js). A memory: a block on the page's tone inside the card, with its date, its text and its delete
// button.
const MEMORY = "flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 rounded-[10px] bg-bg px-3 py-2";

// container: the card that holds the section (it fills it).
export function initBondPanel(container) {
  const heading = el("h3", HEADING, t("bond.title"));
  const hint = el("p", NOTE, t("bond.hint"));
  const status = el("div", "flex min-w-0 flex-col gap-1");
  const affection = affectionBar();
  affection.node.classList.add("max-w-80");
  const error = el("p", "error hidden");
  const memoriesBox = el("div", SECTION);
  const memoriesStatus = el("p", "error hidden");
  const memories = el("div", SECTION);
  memories.append(el("h4", SECTION_TITLE, t("bond.memories")), memoriesBox, memoriesStatus);
  let loadSeq = 0;
  container.replaceChildren(
    heading,
    hint,
    status, affection.node, error, memories,
  );

  function showStanding(data) {
    heading.textContent = data.name || t("bond.title");
    hint.textContent = data.bond_hint || t("bond.hint");
    const lines = [standingLine(data, t), awayLine(data, t), ...relationLines(data, t)];
    status.replaceChildren(...lines.filter(Boolean).map((line) => el("p", TEXT, line)));
    affection.set(data);
    showStatus(error, data.error || "");
  }

  // A memory with "Delete", named after its text so that the rows can be told apart.
  function memoryRow(memory) {
    const date = new Date(memory.created_at).toLocaleDateString(currentLocale());
    const row = el("div", MEMORY);
    const remove = button({ label: t("bond.delete"), variant: "danger", size: "sm", onClick: async () => {
      remove.disabled = true;
      showStatus(memoriesStatus, "");
      try {
        await sendJson(`/api/companion/memories/${memory.id}`, "DELETE");
        row.remove();
        if (!memoriesBox.children.length) showMemories([]);
      } catch (err) {
        remove.disabled = false;
        showStatus(memoriesStatus, t("bond.delete_failed", { message: err.message }));
      }
    } });
    remove.setAttribute("aria-label", t("bond.delete_label", { text: memory.text }));
    remove.classList.add("ml-auto");
    row.append(el("span", "shrink-0 whitespace-nowrap text-sm text-muted", date),
      el("span", "min-w-0 flex-[1_1_14rem] text-sm text-text wrap-anywhere", memory.text), remove);
    return row;
  }

  function showMemories(list) {
    memoriesBox.replaceChildren(...(list.length
      ? list.map(memoryRow)
      : [el("p", NOTE, t("bond.no_memories"))]));
  }

  async function load() {
    const seq = ++loadSeq;
    try {
      const standing = await fetchJson("/api/companion");
      if (seq !== loadSeq) return;
      showStanding(standing);
    } catch (err) {
      if (seq !== loadSeq) return;
      heading.textContent = t("bond.title");
      hint.textContent = t("bond.hint");
      status.replaceChildren();
      affection.set({});
      showStatus(error, t("bond.load_failed", { message: err.message }));
    }
    try {
      const list = await fetchJson("/api/companion/memories");
      if (seq !== loadSeq) return;
      showMemories(list.memories);
      showStatus(memoriesStatus, "");
    } catch (err) {
      if (seq !== loadSeq) return;
      memoriesBox.replaceChildren();
      showStatus(memoriesStatus, t("bond.memories_failed", { message: err.message }));
    }
  }

  return { load };
}
