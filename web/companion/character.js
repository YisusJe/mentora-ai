// The character selector in Profile: lists discovered character packs, shows each character's description, avatar
// availability and any YAML error, and switches the active companion immediately.
import { t } from "../i18n.js";
import { el, fetchJson, sendJson, showStatus } from "../ui.js";
import { button } from "../components/button.js";
import { field, select } from "../components/field.js";
import { HEADING, NOTE } from "../screens/frame.js";

// container: the card that holds the section (it fills it).
// onChanged(updated): runs after a successful switch so dependent companion panels and the avatar reload.
export function initCharacterPicker(container, { onChanged = () => {} } = {}) {
  const picker = select({ id: "character-select" });
  const details = el("p", `${NOTE} hidden`);
  const itemError = el("p", "error hidden");
  const status = el("p", "hint hidden");
  let loaded = false;
  let busy = false;
  let loadSeq = 0;
  let activeId = null;
  let items = [];

  const save = button({
    label: t("character.save"),
    variant: "primary",
    onClick: async () => {
      if (busy || !loaded) return;
      loadSeq += 1;
      setCharacterBusy(true);
      showStatus(status, t("character.saving"), "hint");
      let updated = null;
      try {
        updated = await sendJson("/api/character", "PUT", { character_id: picker.value });
        apply(updated);
        showStatus(status, t("character.saved"), "ok");
      } catch (err) {
        const message = err.message === t("ui.server_down")
          ? t("character.save_server_down")
          : t("character.save_failed", { message: err.message });
        showStatus(status, message);
      } finally {
        setCharacterBusy(false);
      }
      if (updated) onChanged(updated);
    },
  });
  save.classList.add("self-start");

  function setCharacterBusy(value) {
    busy = value;
    picker.disabled = busy || !loaded;
    save.disabled = busy || !loaded;
  }

  function showSelected() {
    const selected = items.find((item) => item.id === picker.value) ?? null;
    const notes = [];
    if (selected?.description) notes.push(selected.description);
    if (selected && !selected.has_avatar) notes.push(t("character.no_avatar"));
    details.textContent = notes.join(" · ");
    details.className = notes.length ? NOTE : `${NOTE} hidden`;
    showStatus(itemError, selected?.error || "");
  }

  function apply(data) {
    items = Array.isArray(data?.characters) ? data.characters : [];
    if (data?.active) activeId = data.active;
    picker.replaceChildren(...items.map((item) => {
      const sourceLabel = item.source === "local" ? t("character.local") : t("character.builtin");
      const option = el("option", "", `${item.name || item.id} (${sourceLabel})`);
      option.value = item.id;
      return option;
    }));
    if (activeId && items.some((item) => item.id === activeId)) picker.value = activeId;
    else if (items.length) picker.value = items[0].id;
    loaded = items.length > 0;
    showSelected();
  }

  picker.addEventListener("change", showSelected);

  container.replaceChildren(
    el("h3", HEADING, t("character.title")),
    field({ label: t("character.label"), control: picker }),
    details,
    itemError,
    el("p", NOTE, t("character.hint")),
    save,
    status,
  );
  setCharacterBusy(false);

  async function load() {
    if (busy) return;
    const seq = ++loadSeq;
    try {
      const data = await fetchJson("/api/characters");
      if (seq !== loadSeq || busy) return;
      apply(data);
      showStatus(status, "", "hint");
    } catch (err) {
      if (seq !== loadSeq || busy) return;
      loaded = false;
      items = [];
      details.textContent = "";
      details.className = `${NOTE} hidden`;
      showStatus(itemError, "");
      showStatus(status, t("character.load_failed", { message: err.message }));
    } finally {
      if (seq === loadSeq) setCharacterBusy(false);
    }
  }

  return { load };
}
