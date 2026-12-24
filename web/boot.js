// Start-up: installs the translator of the interface language, builds the page, wires the screens, the menu, the
// session and the companion together, then starts the first loads.
import { createTranslator, pickLocale, setTranslator, t } from "./i18n.js";
import { $ } from "./ui.js";
import { mountShell } from "./shell.js";
import { initCompanion } from "./companion/companion.js";
import { cancelGreeting, refreshStanding, refreshStatus } from "./companion/greeting.js";
import { initNav, setNavEnabled } from "./nav.js";
import { initConversation, mountConversation } from "./screens/conversation.js";
import { initInterview, mountInterview, setProfileWarning } from "./screens/interview.js";
import { initLessons, loadLessons, mountLessons } from "./screens/lessons.js";
import { initStoriesTab, loadStoriesTab, mountStories } from "./screens/stories.js";
import { initClasses, loadClasses, mountClasses } from "./screens/classes.js";
import { initPronunciation, loadPronunciation, mountPronunciation, showPronStatus } from "./screens/pronunciation.js";
import { initProfile, loadProfilePanels, mountProfile } from "./screens/profile.js";
import { stopPracticeAudio } from "./session/audio.js";
import { initSession, startSession } from "./session/session.js";

function startStoryPractice(id) {
  startSession({ type: "start", mode: "story", story: { id } }, "story", false, 0);
}

function startClass(id) {
  startSession({ type: "start", mode: "class", class: { id } }, "class", false, 0);
}

// What a screen loads when it is shown.
function onScreenShown(screen) {
  if (screen === "stories") loadStoriesTab();
  if (screen === "classes") loadClasses();
  if (screen === "profile") loadProfilePanels();
  if (screen === "pronunciation") {
    showPronStatus("");
    loadPronunciation();
  } else {
    stopPracticeAudio(); // the training audio does not go on playing in another screen
  }
}

// The interview screen asks for a profile while it says nothing about the job or the experience.
function showProfileWarning(profile) {
  const empty = ["target_role", "job_description", "experience"].every((field) => !profile[field].trim());
  setProfileWarning(empty);
}

// The locale files are fetched with revalidation: a copy cached before an update may lack the new keys.
const REVALIDATE = { cache: "no-cache" };

async function getJson(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) throw new Error(`${url} answered ${response.status}`);
  return response.json();
}

// The messages of a locale file next to this module, or null (with a console warning) if it cannot be read.
async function readLocale(code) {
  try {
    return await getJson(new URL(`./locales/${code}.json`, import.meta.url), REVALIDATE);
  } catch (err) {
    console.warn(`The ${code} locale file could not be read.`, err);
    return null;
  }
}

// The locales of index.json ([{ code, name }]), or [] (with a console warning) if it cannot be read.
async function readLocaleIndex() {
  try {
    const list = await getJson(new URL("./locales/index.json", import.meta.url), REVALIDATE);
    return Array.isArray(list) ? list.filter((entry) => typeof entry?.code === "string") : [];
  } catch (err) {
    console.warn("The list of locales could not be read.", err);
    return [];
  }
}

// Picks the interface language (the profile's, else the browser's, else English) and installs its translator, with
// English for the keys it lacks; if its file fails, English; if English fails too, the bare keys. Sets the page's lang.
// Never rejects. Returns the locales of index.json, for the language selector in Profile.
async function installTranslator() {
  try {
    const [profile, locales] = await Promise.all([getJson("/api/profile").catch(() => null), readLocaleIndex()]);
    const codes = locales.length ? locales.map((locale) => locale.code) : ["en"];
    const code = pickLocale(profile?.language ?? null, navigator.languages ?? [], codes);
    const [chosen, english] = await Promise.all([code === "en" ? null : readLocale(code), readLocale("en")]);
    const fallback = english ?? {};
    const locale = chosen ? code : "en";
    setTranslator(createTranslator(locale, chosen ?? fallback, fallback));
    document.documentElement.lang = locale;
    return locales;
  } catch (err) {
    console.warn("The interface language could not be set up; the texts show as keys.", err);
    setTranslator(createTranslator("en", {}));
    return [];
  }
}

export async function boot() {
  const locales = await installTranslator();

  // The whole page is built before any init…: they look their elements up by id.
  mountShell($("app"));
  mountConversation($("tab-conversation"));
  mountInterview($("tab-interview"));
  mountLessons($("tab-lessons"));
  mountStories($("tab-stories"));
  mountClasses($("tab-classes"));
  mountPronunciation($("tab-pronunciation"));
  mountProfile($("tab-profile"));

  // Then the listeners are registered, with the first loads in between (initProfile and initInterview start one each):
  // after the profile and the locale files read above, the requests go out in the same order as before the split: the
  // profile, the interview options, the lessons, the profile panels, the companion, the health check.
  initSession({
    onSetup: () => {
      refreshStanding(); // the streak counts today
      loadStoriesTab();
      loadLessons(); // so the score of the lesson just practised shows
      loadClasses(); // so class passed counts, scores and unlocked solutions refresh on return
    },
    cancelGreeting,
    setNavEnabled,
  });
  initConversation({ startSession });
  initNav({ onShow: onScreenShown });
  initStoriesTab({ startStoryPractice });
  initClasses({ startClass });
  initPronunciation({ onAttempt: refreshStatus });
  initProfile({ onProfile: showProfileWarning, locales });
  initInterview({ startSession });
  initLessons({ startSession });
  loadLessons();
  loadProfilePanels();
  // The companion loads without waiting: the app works the same meanwhile (or without a model). The greeting plays when
  // she appears.
  refreshStanding(initCompanion());

  fetch("/api/health")
    .then((r) => r.json())
    .then((health) => { if (health.warnings.length) $("warnings").textContent = health.warnings.join(" "); })
    .catch(() => { $("warnings").textContent = t("boot.server_down"); });
}
