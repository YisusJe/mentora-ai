// What both columns of the stories tab share (the projects in stories.js, the bank in bank.js): the column with its
// heading. The frame every screen shares (notes, rows, the parts of a card…) is in frame.js.
import { el } from "../ui.js";
import { headRow } from "./frame.js";

// A column has its heading row and its cards on the page background; a long word anywhere in it (a status echoing a
// folder path) wraps instead of pushing the page sideways, since overflow-wrap is inherited. The class is written out
// whole (Tailwind finds it by scanning this file).
const STORIES_COLUMN = "flex min-w-0 flex-col gap-4 wrap-anywhere";

// A column: its heading with its main action (the column's only primary button) beside it. The caller gives it its id
// and appends the rest.
export function storiesColumn(title, action) {
  const node = el("section", STORIES_COLUMN);
  node.append(headRow(title, action));
  return node;
}
