// The AI engine selector in Profile: chooses between the local CLI providers (Antigravity / Claude), shows each one's
// availability on this machine and saves the active provider for upcoming sessions and requests.
import { t } from "../i18n.js";
import { el, fetchJson, sendJson, showStatus } from "../ui.js";
import { button } from "../components/button.js";
import { field, select } from "../components/field.js";
import { HEADING, NOTE } from "../screens/frame.js";

// container: the card that holds the section (it fills it).
export function initBrainPicker(container) {
  const picker = select({ id: "brain-provider-select" });
  const availability = el("p", `${NOTE} hidden`);
  const status = el("p", "hint hidden");
  let loaded = false;
  let busy = false;

  const save = button({
    label: t("brain.save"),
    variant: "primary",
    onClick: async () => {
      setBrainBusy(true);
      showStatus(status, t("brain.saving"), "hint");
      try {
        const updated = await sendJson("/api/brain", "PUT", { provider: picker.value });
        apply(updated);
        showStatus(status, t("brain.saved"), "ok");
      } catch (err) {
        const message = err.message === t("ui.server_down")
          ? t("brain.save_server_down")
          : t("brain.save_failed", { message: err.message });
        showStatus(status, message);
      } finally {
        setBrainBusy(false);
      }
    },
  });
  save.classList.add("self-start");

  function setBrainBusy(value) {
    busy = value;
    picker.disabled = busy || !loaded;
    save.disabled = busy || !loaded;
  }

  function apply(data) {
    const providers = Array.isArray(data?.providers) ? data.providers : [];
    picker.replaceChildren(...providers.map((option) => {
      const item = el("option", "", option.label);
      item.value = option.id;
      item.disabled = !option.available && option.id !== data.provider;
      return item;
    }));
    if (data?.provider) picker.value = data.provider;
    const summary = providers
      .map((option) => `${option.label}: ${t(option.available ? "brain.available" : "brain.unavailable")}`)
      .join(" · ");
    availability.textContent = summary;
    availability.className = summary ? NOTE : `${NOTE} hidden`;
    loaded = providers.length > 0;
  }

  container.replaceChildren(
    el("h3", HEADING, t("brain.title")),
    field({ label: t("brain.provider"), control: picker }),
    availability,
    el("p", NOTE, t("brain.hint")),
    save,
    status,
  );
  setBrainBusy(false);

  async function load() {
    if (busy) return;
    try {
      const data = await fetchJson("/api/brain");
      apply(data);
      showStatus(status, "", "hint");
    } catch (err) {
      loaded = false;
      availability.textContent = "";
      availability.className = `${NOTE} hidden`;
      showStatus(status, t("brain.load_failed", { message: err.message }));
    } finally {
      setBrainBusy(false);
    }
  }

  return { load };
}
