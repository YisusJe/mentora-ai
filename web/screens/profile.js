// The profile tab: the user's details (name, target role, job description, experience and keywords) and the interface
// language, saved together, then the AI engine selector, character selector, and the companion's bond and voice panels, each section on its own card.
import { t } from "../i18n.js";
import { $, el, notInitialized } from "../ui.js";
import { button } from "../components/button.js";
import { card } from "../components/card.js";
import { field, select, textArea, textInput } from "../components/field.js";
import { initBrainPicker } from "../companion/brain.js";
import { initCharacterPicker } from "../companion/character.js";
import { initCompanion } from "../companion/companion.js";
import { cancelGreeting, refreshStanding } from "../companion/greeting.js";
import { initVoicePicker } from "../companion/voice.js";
import { initBondPanel } from "../companion/bond.js";
import { playWav } from "../session/audio.js";
import { COLUMN, HEADING, SECTION, TITLE } from "./frame.js";

const PROFILE_FIELDS = { name: "profile-name", target_role: "target-role", job_description: "job-description", experience: "experience" };

// Set by initProfile.
let onProfile = notInitialized("initProfile");
let brainPicker = { load: notInitialized("initProfile") };
let characterPicker = { load: notInitialized("initProfile") };
let voicePicker = { load: notInitialized("initProfile") };
let companionBond = { load: notInitialized("initProfile") };
let locales = []; // the interface languages that have a locale file: [{ code, name }]
let loadedLanguage = null; // the profile's language as last loaded or saved (null: automatic)

// The label of a profile field in the limit messages.
function fieldLabel(key) {
  if (key === "name") return t("profile.name");
  if (key === "target_role") return t("profile.target_role");
  if (key === "job_description") return t("profile.job_description");
  return t("profile.experience");
}

// A section of the tab: a card with its heading.
function section(title, ...nodes) {
  const node = card();
  node.append(el("h3", HEADING, title), ...nodes);
  return node;
}

// Builds the tab in the screens' centred column (frame.js): the details and the language (the single Save below them
// saves both), then empty cards that initProfile gives to the AI engine selector and the companion's bond and voice panels. The language
// selector only has "automatic" until initProfile adds the locales.
export function mountProfile(panel) {
  const suggest = button({ label: t("profile.suggest"), icon: "sparkles", id: "suggest-vocabulary-btn" });
  suggest.classList.add("self-start");
  const language = select({ id: "profile-language" });
  const automatic = el("option", "", t("profile.language_auto"));
  automatic.value = "";
  language.append(automatic);
  const save = button({ label: t("profile.save"), variant: "primary", id: "save-profile-btn" });
  save.classList.add("self-start");
  const status = el("p", "hint");
  status.id = "profile-status";
  const saving = el("div", SECTION);
  saving.append(save, status);
  const column = el("div", COLUMN);
  column.append(
    el("h2", TITLE, t("profile.title")),
    section(t("profile.details"),
      field({ label: t("profile.name"),
        control: textInput({ id: "profile-name", maxLength: 200, placeholder: t("profile.name_placeholder") }) }),
      field({ label: t("profile.target_role"),
        control: textInput({ id: "target-role", placeholder: t("profile.target_role_placeholder") }) }),
      field({ label: t("profile.job_description_paste"), control: textArea({ id: "job-description", rows: 8 }) }),
      field({ label: t("profile.experience"),
        control: textArea({ id: "experience", rows: 8, placeholder: t("profile.experience_placeholder") }) }),
      field({ label: t("profile.vocabulary"), hint: t("profile.vocabulary_hint"),
        control: textArea({ id: "profile-vocabulary", rows: 3, placeholder: t("profile.vocabulary_placeholder") }) }),
      suggest),
    section(t("profile.language_title"), field({ label: t("profile.language"), control: language })),
    saving,
    card({ id: "brain-provider" }),
    card({ id: "companion-character" }),
    card({ id: "companion-bond" }),
    card({ id: "companion-voice" }),
  );
  panel.append(column);
}

function showProfile(profile) {
  for (const [key, id] of Object.entries(PROFILE_FIELDS)) $(id).value = profile[key];
  $("profile-vocabulary").value = (profile.vocabulary || []).join(", ");
  loadedLanguage = profile.language ?? null;
  // A saved language without a locale file shows as automatic (and is saved as automatic).
  $("profile-language").value = locales.some((locale) => locale.code === loadedLanguage) ? loadedLanguage : "";
  onProfile(profile);
}

function parseTerms(text) {
  return text.split(/[,\n]/).map((term) => term.trim()).filter(Boolean);
}

function setProfileBusy(saving, suggesting) {
  $("save-profile-btn").disabled = saving || suggesting;
  $("suggest-vocabulary-btn").disabled = saving || suggesting;
  // The fields are locked too: whatever were typed during the suggestion, showProfile() would overwrite it.
  for (const id of [...Object.values(PROFILE_FIELDS), "profile-vocabulary", "profile-language"]) {
    $(id).disabled = saving || suggesting;
  }
}

// The text of a profile 422: the server's own message as received (e.g. a language without a file), or one according
// to the fields over their limit (`detail` is then FastAPI's list).
function profileLimitMessage(detail) {
  if (typeof detail === "string" && detail) return detail;
  if (!Array.isArray(detail)) return t("profile.invalid");
  const fields = detail.map((d) => d.loc?.[d.loc.length - 1]).filter((key) => Object.hasOwn(PROFILE_FIELDS, key));
  const keywordsError = detail.some((d) => Array.isArray(d.loc) && d.loc.includes("vocabulary"));
  if (keywordsError) return t("profile.vocabulary_limit");
  if (fields.length === 1 && fields[0] === "name") return t("profile.name_limit");
  if (fields.length) return t("profile.fields_limit", { fields: fields.map(fieldLabel).join(", ") });
  return t("profile.invalid");
}

// Asks Claude for keywords from the form's current texts. Returns {terms} or {error}.
async function requestVocabulary() {
  const payload = {};
  for (const key of ["target_role", "job_description", "experience"]) payload[key] = $(PROFILE_FIELDS[key]).value;
  let response;
  try {
    response = await fetch("/api/profile/vocabulary", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
  } catch {
    return { error: t("ui.server_down") };
  }
  const data = await response.json().catch(() => ({}));
  if (response.status === 422) return { error: profileLimitMessage(data.detail) };
  if (!response.ok) {
    const detail = typeof data.detail === "string" && data.detail;
    return { error: detail || t("ui.error_status", { status: response.status }) };
  }
  return { terms: Array.isArray(data.vocabulary) ? data.vocabulary : [] };
}

async function suggestVocabulary() {
  setProfileBusy(false, true);
  setProfileStatus("", t("profile.suggesting"));
  try {
    const result = await requestVocabulary();
    if (result.error) {
      setProfileStatus("error", result.error);
    } else {
      $("profile-vocabulary").value = result.terms.join(", ");
      setProfileStatus("ok", t("profile.review_keywords"));
    }
  } finally {
    setProfileBusy(false, false);
  }
}

function setProfileStatus(kind, text) {
  $("profile-status").className = `hint ${kind}`;
  $("profile-status").textContent = text;
}

async function saveProfile() {
  setProfileBusy(true, false);
  try {
    await saveProfileNow();
  } finally {
    setProfileBusy(false, false);
  }
}

async function saveProfileNow() {
  const body = {};
  for (const [key, id] of Object.entries(PROFILE_FIELDS)) body[key] = $(id).value;
  let vocabulary = parseTerms($("profile-vocabulary").value);
  let suggestionError = "";
  const hasContext = ["target_role", "job_description", "experience"].some((key) => body[key].trim());
  if (!vocabulary.length && hasContext) {
    setProfileStatus("", t("profile.generating"));
    const result = await requestVocabulary();
    if (result.error) {
      suggestionError = result.error;
    } else {
      vocabulary = result.terms;
      $("profile-vocabulary").value = vocabulary.join(", ");
    }
  }
  body.vocabulary = vocabulary;
  body.language = $("profile-language").value || null;
  setProfileStatus("", t("profile.saving"));
  let response;
  try {
    response = await fetch("/api/profile", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch {
    setProfileStatus("error", t("profile.save_server_down"));
    return;
  }
  if (response.status === 422) {
    const detail = await response.json().then((data) => data.detail || []).catch(() => []);
    setProfileStatus("error", t("profile.not_saved", { reason: profileLimitMessage(detail) }));
    return;
  }
  if (!response.ok) {
    setProfileStatus("error", t("profile.save_failed", { status: response.status }));
    return;
  }
  const saved = await response.json();
  const languageChanged = (saved.language ?? null) !== loadedLanguage;
  showProfile(saved);
  if (suggestionError) setProfileStatus("error", t("profile.saved_without_keywords", { reason: suggestionError }));
  else setProfileStatus("ok", t("profile.saved"));
  if (languageChanged) location.reload(); // the whole interface is built again in the new language
}

// Registers the save and suggest buttons, fills the language selector, loads the profile and builds the voice and bond
// panels of the companion. `onProfile(profile)` runs each time a profile is loaded or saved; `locales` is the list of
// index.json ([{ code, name }]), each shown by its own name.
export function initProfile(callbacks) {
  ({ onProfile, locales } = callbacks);
  for (const locale of locales) {
    const option = el("option", "", locale.name);
    option.value = locale.code;
    $("profile-language").append(option);
  }
  $("save-profile-btn").addEventListener("click", saveProfile);
  $("suggest-vocabulary-btn").addEventListener("click", suggestVocabulary);

  fetch("/api/profile")
    .then((r) => {
      if (!r.ok) throw new Error(`error ${r.status}`);
      return r.json();
    })
    .then(showProfile)
    .catch(() => setProfileStatus("error", t("profile.load_failed")));

  brainPicker = initBrainPicker($("brain-provider"));
  characterPicker = initCharacterPicker($("companion-character"), {
    onChanged: () => {
      cancelGreeting();
      refreshStanding(initCompanion());
      companionBond.load();
      voicePicker.load();
    },
  });
  voicePicker = initVoicePicker($("companion-voice"), (url) => playWav(url));
  companionBond = initBondPanel($("companion-bond"));
}

// Loads the AI engine, character, voice and bond panels: at start-up and each time the profile tab is shown.
export function loadProfilePanels() {
  brainPicker.load();
  characterPicker.load();
  voicePicker.load();
  companionBond.load();
}
