// A headless Chrome driven over the DevTools protocol, shared by the browser checks (see README.md). Needs
// `node --experimental-websocket` on Node 20. CHROME_PATH overrides the browser, BASE_URL the app's address.
import { spawn } from "node:child_process";
import { join } from "node:path";
import { tmpdir } from "node:os";

const CHROME = process.env.CHROME_PATH ?? "C:/Program Files/Google/Chrome/Application/chrome.exe";
export const BASE_URL = process.env.BASE_URL ?? "http://localhost:8001";
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export async function launch({ port = 9334, args = [] } = {}) {
  const profileDir = join(process.env.SHOTS_PROFILE ?? tmpdir(), `cdp-profile-${port}`);
  const chrome = spawn(CHROME, ["--headless=new", `--remote-debugging-port=${port}`, `--user-data-dir=${profileDir}`,
    "--no-first-run", ...(process.env.SHOW_SCROLLBARS ? [] : ["--hide-scrollbars"]), "--mute-audio", ...args, "about:blank"], { stdio: "ignore" });
  let targets;
  for (let i = 0; i < 50 && !targets; i++) {
    await sleep(200);
    try { targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json(); } catch { /* not up yet */ }
  }
  const page = targets.find((t) => t.type === "page");
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r) => ws.addEventListener("open", r, { once: true }));
  let next = 0;
  const pending = new Map();
  const errors = [];
  ws.addEventListener("message", (m) => {
    const msg = JSON.parse(m.data);
    if (msg.id && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id); }
    else if (msg.method === "Runtime.exceptionThrown") {
      errors.push(msg.params.exceptionDetails.exception?.description ?? msg.params.exceptionDetails.text);
    }
  });
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++next;
    pending.set(id, (msg) => (msg.error ? reject(new Error(`${method}: ${msg.error.message}`)) : resolve(msg.result)));
    ws.send(JSON.stringify({ id, method, params }));
  });
  const evaluate = async (expression) => {
    const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(`evaluate: ${r.exceptionDetails.exception?.description ?? expression}`);
    return r.result.value;
  };
  const key = async (keyName, { shift = false } = {}) => {
    const codes = { Tab: 9, Escape: 27, Enter: 13, " ": 32 };
    const base = { key: keyName, code: keyName === " " ? "Space" : keyName, windowsVirtualKeyCode: codes[keyName],
      modifiers: shift ? 8 : 0 };
    // Enter and space activate a focused button only with their character event: send keyDown with text for them.
    const text = keyName === "Enter" ? "\r" : keyName === " " ? " " : undefined;
    await send("Input.dispatchKeyEvent", text ? { type: "keyDown", text, ...base } : { type: "rawKeyDown", ...base });
    await send("Input.dispatchKeyEvent", { type: "keyUp", ...base });
    await sleep(80);
  };
  const mouse = async (type, x, y) =>
    send("Input.dispatchMouseEvent", { type, x, y, button: "left", buttons: type === "mouseReleased" ? 0 : 1,
      clickCount: type === "mouseMoved" ? 0 : 1 });
  const click = async (x, y) => { await mouse("mousePressed", x, y); await mouse("mouseReleased", x, y); await sleep(150); };
  const drag = async (x, y, dy, steps = 8) => {
    await mouse("mousePressed", x, y);
    for (let i = 1; i <= steps; i++) await mouse("mouseMoved", x, y + (dy * i) / steps);
    await mouse("mouseReleased", x, y + dy);
    await sleep(500);
  };
  const close = async () => {
    try {
      const { webSocketDebuggerUrl } = await (await fetch(`http://127.0.0.1:${port}/json/version`)).json();
      const b = new WebSocket(webSocketDebuggerUrl);
      await new Promise((r) => b.addEventListener("open", r, { once: true }));
      b.send(JSON.stringify({ id: 1, method: "Browser.close" }));
      await sleep(300);
    } catch { /* already gone */ }
    ws.close();
    chrome.kill();
  };
  await send("Page.enable");
  await send("Runtime.enable");
  await send("Network.enable");
  await send("Network.setCacheDisabled", { cacheDisabled: true });
  return { send, evaluate, key, click, drag, close, errors };
}
