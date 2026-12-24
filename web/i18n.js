// Translation core: pure functions plus the app's installed translator. No imports, no side effects.

// Fills "{name}" placeholders; a placeholder without a parameter is left as is.
function fill(text, params) {
  if (!params) return text;
  return text.replace(/\{(\w+)\}/g, (hole, name) => (Object.hasOwn(params, name) ? String(params[name]) : hole));
}

export function createTranslator(locale, messages, fallback = {}) {
  const plurals = new Intl.PluralRules(locale);
  // The plural form of a message object by params.count, falling back to "other".
  const pluralForm = (forms, params) => {
    const count = params ? params.count : undefined;
    if (count === undefined || count === null) return forms.other;
    return forms[plurals.select(Number(count))] ?? forms.other;
  };
  const translate = (key, params) => {
    let message;
    if (Object.hasOwn(messages, key)) message = messages[key];
    else if (Object.hasOwn(fallback, key)) message = fallback[key];
    if (message === undefined || message === null) return key;
    const text = typeof message === "string" ? message : pluralForm(message, params);
    return typeof text === "string" ? fill(text, params) : key;
  };
  Object.defineProperty(translate, "locale", { value: locale, enumerable: true });
  return translate;
}

// The saved language if it has a file; else the first browser language (its base, "es-MX" -> "es") that has one; else "en".
export function pickLocale(saved, browserLanguages, available) {
  if (saved && available.includes(saved)) return saved;
  for (const language of browserLanguages || []) {
    const base = String(language).toLowerCase().split("-")[0];
    if (available.includes(base)) return base;
  }
  return "en";
}

let installed = null;

export function setTranslator(translator) {
  installed = translator;
}

export function t(key, params) {
  return installed ? installed(key, params) : key;
}

export function currentLocale() {
  return installed ? installed.locale : "en";
}
