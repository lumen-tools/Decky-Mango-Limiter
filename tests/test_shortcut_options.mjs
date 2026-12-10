// Tests the safe reading and writing of launch options with a non-Steam game (RetroDECK shortcut),
// with a stand-in for Steam (the functions are taken from src/index.tsx).
// usage: node tests/test_shortcut_options.mjs   (after pnpm install)
import { readFileSync } from "fs";
import { createRequire } from "module";
const require = createRequire(new URL("../package.json", import.meta.url));
const ts = require("typescript");
const src = readFileSync(new URL("../src/index.tsx", import.meta.url), "utf8");
const pick = (from, to) => src.slice(src.indexOf(from), src.indexOf(to));
const code =
  pick("// Steam's launch options of a game.", "// \"MANGOHUD=1 MANGOHUD_CONFIGFILE") +
  pick("const PART_RE", "// Whether the launch options carry");
const js = ts.transpileModule(code + "\nreturn { readLaunchOptions, writeLaunchOptions, stripPart, addPart };", {
  compilerOptions: { target: ts.ScriptTarget.ES2020 },
}).outputText;

// Steam stand-in: answers(appid) gives the details callbacks in order; writes are recorded
let stored = "";
let answers = [];
const writes = [];
const SteamClient = {
  Apps: {
    RegisterForAppDetails: (_id, cb) => {
      const list = answers.length ? answers.shift() : [{ strShortcutLaunchOptions: stored }];
      list.forEach((d, i) => setTimeout(() => cb(d), i * 5));
      return { unregister() {} };
    },
    SetShortcutLaunchOptions: (_id, v) => { stored = v; writes.push(v); },
    SetAppLaunchOptions: () => { throw new Error("wrong setter for a shortcut"); },
  },
};
const logs = [];
const f = new Function("SteamClient", "log", js)(SteamClient, (m) => logs.push(m));

let ok = true;
const check = (c, t) => { console.log((c ? "PASS " : "FAIL ") + t); ok &&= c; };
const rom = 'run net.retrodeck.retrodeck "/run/media/deck/SD/retrodeck/roms/psx/Crash Team Racing (USA).chd"';
const part = "MANGOHUD=1 MANGOHUD_CONFIGFILE=/home/deck/.config/decky-mango-limiter/2196588803.conf";

stored = rom;
// Steam first answers without the field, then with it: the first answer is not taken for ""
answers = [[{}, { strShortcutLaunchOptions: rom }]];
const read = await f.readLaunchOptions("2196588803", true);
check(read === rom, "an answer without the launch options is waited past, not taken for empty");

let before = await f.readLaunchOptions("2196588803", true);
let next = f.addPart(before, part);
check(await f.writeLaunchOptions("2196588803", true, before, next, f.stripPart), "turning on is written");
check(stored === `${part} %command% ${rom}`, "on: the start command stays behind %command%");
before = stored;
check(await f.writeLaunchOptions("2196588803", true, before, f.stripPart(before), f.stripPart), "turning off is written");
check(stored.includes(rom) && !stored.includes("MANGOHUD"), "off: the start command is still there");

// a write that would lose the start command is refused
const n = writes.length;
check(!(await f.writeLaunchOptions("2196588803", true, stored, `${part} %command%`, f.stripPart)), "losing the start command is refused");
check(writes.length === n && stored.includes(rom), "nothing written then");

// based on an empty read while Steam really holds the start command: refused on the second read
check(!(await f.writeLaunchOptions("2196588803", true, "", `${part} %command%`, f.stripPart)), "a change based on a wrong read is refused");
check(writes.length === n && stored.includes(rom), "the start command survives");
check(logs.some((l) => l.includes("NOT changed")) && logs.some((l) => l.includes("->")), "every change and refusal is logged");

console.log(ok ? "ALL OK" : "SOME FAILED");
process.exit(ok ? 0 : 1);
