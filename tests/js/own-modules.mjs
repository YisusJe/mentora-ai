// Shared by the tests that scan the front end (not a test file itself): where web/ is and which modules are its own.
import { readdirSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

export const WEB = fileURLToPath(new URL("../../web/", import.meta.url));

// Every own .js file under web/, without the vendored libraries.
export function ownModules(dir = WEB) {
  const found = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name !== "vendor") found.push(...ownModules(path));
    } else if (entry.name.endsWith(".js")) {
      found.push(path);
    }
  }
  return found;
}
