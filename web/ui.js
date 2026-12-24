// Interface helpers shared by the screens, the session and the companion.
import { t } from "./i18n.js";

export const $ = (id) => document.getElementById(id);

// The starting value of a callback that `init` sets: a call that comes before `init` fails with a readable error.
export function notInitialized(init) {
  return () => {
    throw new Error(`${init}() has not been called`);
  };
}

export function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text; // always textContent: the text may come from Claude
  return node;
}

// The status line of a block: without text it is hidden.
export function showStatus(node, text, kind = "error") {
  node.className = text ? kind : `${kind} hidden`;
  node.textContent = text;
}

// Asks the API for JSON. Rejects with an Error carrying the server's `detail` (in Spanish) or "the server is not
// answering".
export async function fetchJson(url, options = {}) {
  let response;
  try {
    response = await fetch(url, options);
  } catch {
    throw new Error(t("ui.server_down"));
  }
  if (!response.ok) throw await responseError(response);
  if (response.status === 204) return null;
  return response.json().catch(() => { throw new Error(t("ui.invalid_response")); });
}

export function postJson(url, body) {
  return fetchJson(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}

export async function responseError(response) {
  const data = await response.json().catch(() => null);
  const detail = data?.detail;
  if (typeof detail === "string" && detail) return new Error(detail);
  return new Error(response.status === 422 ? t("ui.invalid_request") : t("ui.error_status", { status: response.status }));
}

// Like postJson, but with the method (PUT, DELETE…) and, if there is one, a JSON body.
export function sendJson(url, method, body) {
  const options = { method };
  if (body !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  return fetchJson(url, options);
}
