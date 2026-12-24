// Where the session's boxes go by the window's width (web/session/layout.js): from medium up the class panel above the
// chat and the rest in the feedback column; on narrow screens the help and the class in the collapsible panel, the
// report in the summary view and the turns' cards in the bottom sheet. Moving the nodes is checked with the whole page
// (page.test.mjs).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { WEB } from "./own-modules.mjs";
import { NARROW_QUERY, placement } from "../../web/session/layout.js";

test("placement: the class above the chat and everything else in the column on wide and medium screens", () => {
  assert.deepEqual(placement(false), { classBox: "top", storyBox: "aside", lessonBox: "aside", reportBox: "aside",
    feedbackList: "aside" });
});

test("placement: on narrow screens the help panel, the summary view and the sheet", () => {
  assert.deepEqual(placement(true), { classBox: "help", storyBox: "help", lessonBox: "help", reportBox: "summary",
    feedbackList: "sheet" });
});

test("narrow in the code is the stylesheet's max-md: under the md breakpoint, as a strict range", () => {
  const css = readFileSync(join(WEB, "styles", "app.css"), "utf8");
  const md = /--breakpoint-md:\s*(\d+)px/.exec(css)?.[1];
  assert.ok(md, "app.css sets the md breakpoint in px");
  assert.equal(NARROW_QUERY, `(width < ${md}px)`);
});
