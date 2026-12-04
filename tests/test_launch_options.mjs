// Tests the launch-option editing of the frontend (the functions are taken from src/index.tsx).
// usage: node tests/test_launch_options.mjs   (after pnpm install)
import { readFileSync } from "fs";
import { createRequire } from "module";
const require = createRequire(new URL("../package.json", import.meta.url));
const ts = require("typescript");
const src = readFileSync(new URL("../src/index.tsx", import.meta.url), "utf8");
const pick = (from, to) => src.slice(src.indexOf(from), src.indexOf(to));
const code = pick("const PART_RE", "// Adds or removes the limiter") + pick("function fits(", "// ---------------------------------------------------------------------------------------------\n// UI");
const js = ts.transpileModule(code + "\nreturn { stripPart, addPart, fits };", { compilerOptions: { target: ts.ScriptTarget.ES2020 } }).outputText;
const f = new Function(js)();

let ok = true;
const check = (c, t) => { console.log((c ? "PASS " : "FAIL ") + t); ok &&= c; };
const part = "MANGOHUD=1 MANGOHUD_CONFIGFILE=/home/deck/.config/decky-mango-limiter/1245620.conf";
check(f.addPart("", part) === `${part} %command%`, "empty options: part and %command%");
check(f.addPart("gamemoderun %command% -dx11", part) === `${part} gamemoderun %command% -dx11`, "in front of a wrapper, the user's options stay");
check(f.addPart("PROTON_LOG=1 ~/ls-deck-run 570 %command%", part) === `${part} PROTON_LOG=1 ~/ls-deck-run 570 %command%`, "in front of another plugin's wrapper");
check(f.addPart(`${part} %command%`, part) === `${part} %command%`, "added once only");
check(f.addPart("-novid", part) === `${part} %command% -novid`, "options without %command%");
check(f.stripPart(`${part} %command%`) === "", "removed: options empty again");
check(f.stripPart(`${part} PROTON_LOG=1 %command% -dx11`) === "PROTON_LOG=1 %command% -dx11", "removed, the rest stays");
check(f.stripPart("MANGOHUD=1 %command%") === "MANGOHUD=1 %command%", "the user's own MangoHud stays");
const gl = "env DECKY_MANGO_LIMITER_GL=1 mangohud";
check(f.addPart("", part, true) === `${part} ${gl} %command%`, "OpenGL: MangoHud's command right before %command%");
check(f.addPart("gamemoderun %command% -dx11", part, true) === `${part} gamemoderun ${gl} %command% -dx11`, "OpenGL: behind another wrapper");
check(f.addPart(`${part} ${gl} %command%`, part, false) === `${part} %command%`, "OpenGL part goes when no longer needed");
check(f.stripPart(`${part} gamemoderun ${gl} %command% -x`) === "gamemoderun %command% -x", "removed with the OpenGL part");
check(f.stripPart("mangohud %command%") === "mangohud %command%", "the user's own mangohud stays");
check(f.fits(40, 40) && f.fits(30, 60) && !f.fits(40, 60) && f.fits(45, 90), "fitting refresh rates");
console.log(ok ? "ALL OK" : "SOME FAILED");
process.exit(ok ? 0 : 1);
