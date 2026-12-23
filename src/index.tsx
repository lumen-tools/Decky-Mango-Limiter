// Decky Mango Limiter - Decky frontend.
// Limits games with MangoHud's own frame limiter (early or late). Each game is on or off by itself,
// with its own frame rate and method (no global settings since 1.1.0).
// Launch-option helpers adapted from Decky Smooth Frames (same author).
import { PanelSection, PanelSectionRow, Router, SliderField, ToggleField, findModuleExport, findVar, staticClasses } from "@decky/ui";
import { ButtonItem, DropdownItem } from "./menufocus";
import { callable, definePlugin, toaster } from "@decky/api";
import { useEffect, useRef, useState } from "react";
import { MdSpeed } from "react-icons/md";
import { askDelete, GamesPage, ListedGame, OpenGamesButton } from "./games";
import { MangoFlatpakSection } from "./flatpak";

// ---------------------------------------------------------------------------------------------
// backend
// ---------------------------------------------------------------------------------------------

type Method = "early" | "late";

interface Info {
  model: "lcd" | "oled" | null;
  refresh_rates: number[];
  default_fps: number;
  // the display that shows the game, checked now (rates: an external display's is the one it runs at)
  display?: { external: boolean; rates: number[]; max_hz: number; builtin_rates: number[] };
  layer: string | null; // the MangoHud layer's manifest, null if MangoHud is not installed
}

interface Settings {
  enabled: boolean;
  fps: number;
  method: Method;
}

// What a game without its own profile starts with. fps null: the screen's highest refresh rate (with
// Early like Steam's own frame limit: nothing changes until the frame rate is lowered).
interface DefaultSettings {
  fps: number | null;
  method: Method;
}

// A game's settings. profile: false for a game without any (it is off). own: they are its own profile
// (else the game was turned on in the list and takes the default profile when it starts).
interface Game extends Settings {
  appid: string;
  name: string;
  profile: boolean;
  own: boolean;
  attached: boolean; // the game's launch options carry the limiter
  part: string; // what goes in front of %command%
  gl: boolean; // the game draws with OpenGL: MangoHud's command goes right before %command% as well
}

interface Live {
  running: boolean;
  loaded: boolean; // MangoHud is loaded in the game
  limit: number; // the limit in the game's MangoHud file now (0: none)
  why: "" | "off" | "anti_cheat" | "frame_generation" | "plugin_off";
  anti_cheat: boolean;
  anti_cheat_ok: boolean;
  frame_generation_by: string | null;
  // what Decky Smooth Frames or Decky LS does in this game (it then limits it, not the Mango Limiter)
  other: { name: string; limit: number; output: number; frame_generation: boolean } | null;
  external: boolean; // an external display is connected
  with_option: boolean; // the game was started with the limiter's launch option
  opengl: boolean; // it draws with OpenGL only (MangoHud's Vulkan layer cannot join)
  mangohud_command: boolean; // MangoHud's "mangohud" command is installed
  with_gl: boolean; // started through MangoHud's command
}

const getInfo = callable<[], Info>("get_info");
const getGame = callable<[appid: string, name: string], Game>("get_game");
const setGame = callable<[appid: string, name: string, enabled: boolean, fps: number, method: Method, own: boolean], Game>("set_game");
const deleteGame = callable<[appid: string], Game>("delete_game");
const getProfiles = callable<[], { appid: string; name: string; own: boolean }[]>("profiles");
const getDefaultProfile = callable<[], DefaultSettings>("get_default_profile");
const setDefaultProfile = callable<[fps: number | null, method: Method], DefaultSettings>("set_default_profile");
const setAttached = callable<[appid: string, name: string, on: boolean], Game>("attached");
const attachedGames = callable<[alone: boolean], Record<string, string>>("attached_games");
const getLive = callable<[appid: string], Live>("get_live");

// After a game's start, also with the panel closed: a game that started with the limiter but draws
// with OpenGL (MangoHud's Vulkan layer is not in it) gets MangoHud's command right away, from its
// next start. Before, only the open panel switched it, after 20 s.
const watching = new Set<string>();
async function switchToOpenGL(appid: string, name: string): Promise<void> {
  if (watching.has(appid)) return;
  watching.add(appid);
  try {
    for (let i = 0; i < 60; i++) {
      await new Promise((r) => setTimeout(r, 2000));
      const l = await getLive(appid);
      if (!l.running || l.loaded) return;
      if (!l.with_option || !l.opengl) continue;
      const g = await getGame(appid, name);
      if (!g.enabled || g.gl) return;
      if (!l.mangohud_command) {
        log(`Game ${appid} draws with OpenGL, but MangoHud's command is not installed`);
        return;
      }
      await setGl(appid, name, true);
      await ensureAttached(appid, name);
      log(`Game ${appid} draws with OpenGL: launch option now with MangoHud's command`);
      toaster.toast({ title: "Decky Mango Limiter", body: `${name} uses OpenGL: restart it once more to limit it.` });
      return;
    }
  } catch {
    /* the game runs without the limiter */
  } finally {
    watching.delete(appid);
  }
}
const pluginsRunning = callable<[], string[]>("plugins_running");
const setGl = callable<[appid: string, name: string, on: boolean], Game>("set_gl");
const graphics = callable<[appid: string], { running: boolean; opengl: boolean; vulkan: boolean; mangohud_command: boolean }>(
  "graphics",
);

// The first start of a game, before its launch option exists: watches what it draws with (up to
// 2 minutes), so an OpenGL game gets MangoHud's command right away and needs only one restart.
// Games whose first-start check runs now (the panel asks to keep them open meanwhile).
const settingUp = new Set<string>();
const settingUpListeners = new Set<() => void>();
const notifySettingUp = () => settingUpListeners.forEach((f) => f());

async function detectOpenGL(appid: string, name: string): Promise<void> {
  settingUp.add(appid);
  notifySettingUp();
  try {
    await detectOpenGLRun(appid, name);
  } finally {
    settingUp.delete(appid);
    notifySettingUp();
  }
}

async function detectOpenGLRun(appid: string, name: string): Promise<void> {
  // Usually decided within seconds (as soon as the game opens its window); a slow start can take
  // longer, then the user is told to keep the game open. The limit is generous on purpose: quitting
  // ends the wait at once (the launch option is added right away), so waiting longer costs
  // nothing. Undecided, the game gets the Vulkan option and an OpenGL game is switched later.
  for (let i = 0; i < 120; i++) {
    if (i === 3)
      toaster.toast({ title: "Decky Mango Limiter", body: `Setting up the limiter: keep ${name} open a few seconds.` });
    let gr;
    try {
      gr = await graphics(appid);
    } catch {
      return;
    }
    if (!gr.running || gr.vulkan) return;
    if (gr.opengl) {
      if (gr.mangohud_command) {
        await setGl(appid, name, true);
        log(`Game ${appid} draws with OpenGL: its launch option gets MangoHud's command`);
      }
      return;
    }
    await new Promise((r) => setTimeout(r, 1000));
  }
}
const getSteamAuto = callable<[], boolean>("get_steam_auto");
const setSteamAuto = callable<[on: boolean], boolean>("set_steam_auto");
const backendLog = callable<[message: string], void>("log");
const log = (message: string) => {
  console.log(`[Mango Limiter] ${message}`);
  backendLog(message).catch(() => {});
};
const gamescopeState = callable<[], { refresh: number | null; fps_limit: number | null; output: number | null }>("gamescope_state");
const enforceGamescope = callable<[hz: number], string[]>("enforce_gamescope");
const steamTarget = callable<[appid: string], { limit: number; auto: boolean; external: boolean }>("steam_target");
const setAntiCheatAllowed = callable<[appid: string, allow: boolean], boolean>("set_anti_cheat_allowed");
const antiCheatAllowedCount = callable<[], number>("anti_cheat_allowed_count");
const resetAntiCheat = callable<[], number>("reset_anti_cheat");
const installedGames = callable<[], { appid: string; name: string }[]>("installed_games");
const gameCheck = callable<[string], { anti_cheat: boolean; anti_cheat_allowed: boolean; frame_generation_by: string }>(
  "game_check",
);

// ---------------------------------------------------------------------------------------------
// Steam launch options
// ---------------------------------------------------------------------------------------------

const SHORTCUT_APP_TYPE = 1073741824;

interface RunningApp {
  appid: string;
  name: string;
}



// Steam reports no running game for a moment now and then (since its client update of 16.12.2026,
// e.g. while one of its menus is open). The panel keeps the game until Steam has reported none, or
// another one, for 4 s: dropping and rebuilding the game's settings took away the control that had
// the focus, and the press went on to another one ("Delete all game profiles").
let appMissingSince = 0;
function followApp<T extends { appid: string }>(prev: T | null, now: T | null): T | null {
  if (prev && now?.appid !== prev.appid) {
    if (!appMissingSince) appMissingSince = Date.now();
    if (Date.now() - appMissingSince < 4000) return prev;
  }
  appMissingSince = 0;
  return prev?.appid === now?.appid ? prev : now;
}
function currentApp(): RunningApp | null {
  const app = Router.MainRunningApp;
  if (!app || !app.appid) return null;
  return { appid: String(app.appid), name: app.display_name || `App ${app.appid}` };
}

function appName(appid: string): string {
  try {
    return appStore.GetAppOverviewByAppID(Number(appid))?.display_name || `App ${appid}`;
  } catch {
    return `App ${appid}`;
  }
}

function isShortcut(appid: string): boolean {
  try {
    return Number(appStore.GetAppOverviewByAppID(Number(appid))?.app_type) === SHORTCUT_APP_TYPE;
  } catch {
    return false;
  }
}

// Steam's launch options of a game. A non-Steam game (shortcut) keeps its whole start command there
// (e.g. RetroDECK: run net.retrodeck.retrodeck "<rom>"), so they are read with care: only an answer
// from Steam that really holds them counts. An answer without them is not taken for empty launch
// options (written back, that would overwrite the start command); the next answer is waited for.
function readLaunchOptions(appid: string, shortcut: boolean): Promise<string> {
  return new Promise((resolve, reject) => {
    let done = false;
    let reg: { unregister: () => void } | null = null;
    const finish = (value: string | null, err?: string) => {
      if (done) return;
      done = true;
      // the callback may fire synchronously, before `reg` is assigned
      setTimeout(() => reg?.unregister(), 0);
      if (value === null) reject(new Error(err ?? "Could not read launch options"));
      else resolve(value);
    };
    reg = SteamClient.Apps.RegisterForAppDetails(Number(appid), (details) => {
      const opts = shortcut ? details?.strShortcutLaunchOptions : details?.strLaunchOptions;
      if (typeof opts === "string") finish(opts);
      else if (!shortcut && details) finish(""); // a Steam game without launch options
    });
    setTimeout(() => finish(null, "Timed out reading launch options"), 4000);
  });
}

// Changes a game's launch options from `before` to `next`, only when it is safe, and logs every
// change (before and after). `rest` strips the plugin's own part: everything else (a shortcut's
// start command, the user's own options) must stay exactly as it was. Steam's launch options are
// read once more right before writing and must still be `before`. False: nothing was written.
async function writeLaunchOptions(
  appid: string,
  shortcut: boolean,
  before: string,
  next: string,
  rest: (opts: string) => string,
): Promise<boolean> {
  if (next === before) return true;
  const kind = shortcut ? "non-Steam game" : "game";
  const others = (opts: string) => rest(opts).replace(/%command%/g, " ").replace(/\s+/g, " ").trim();
  if (others(next) !== others(before)) {
    log(`Launch options of ${kind} ${appid} NOT changed: the change would touch more than the plugin's part ("${before}" -> "${next}")`);
    return false;
  }
  let again: string;
  try {
    again = await readLaunchOptions(appid, shortcut);
  } catch (e) {
    log(`Launch options of ${kind} ${appid} NOT changed: Steam did not return them again (${e})`);
    return false;
  }
  if (again !== before) {
    log(`Launch options of ${kind} ${appid} NOT changed: Steam returned different ones on a second read ("${before}", then "${again}")`);
    return false;
  }
  if (shortcut) SteamClient.Apps.SetShortcutLaunchOptions(Number(appid), next);
  else SteamClient.Apps.SetAppLaunchOptions(Number(appid), next);
  log(`Launch options of ${kind} ${appid}: "${before}" -> "${next}"`);
  return true;
}

// "MANGOHUD=1 MANGOHUD_CONFIGFILE=<…/decky-mango-limiter/…conf>" in front of %command%
const PART_RE = /\s*MANGOHUD=1\s+MANGOHUD_CONFIGFILE=\S*decky-mango-limiter\S*/g;

// OpenGL games: MangoHud's own command, right before %command% (behind any other wrapper). "env"
// keeps it a plain command wherever it stands; the variable marks it as the plugin's.
const GL_PART = "env DECKY_MANGO_LIMITER_GL=1 mangohud";
const GL_RE = /\s*env DECKY_MANGO_LIMITER_GL=1 mangohud(?=\s|$)/g;

function stripPart(opts: string): string {
  let out = opts.replace(PART_RE, " ").replace(GL_RE, " ").replace(/\s{2,}/g, " ").trim();
  if (out === "%command%") out = "";
  return out;
}

// Environment variables only work at the very start of the launch options: in front of a wrapper
// such as "gamemoderun %command%" they reach the game through it; after it they would be taken
// for the program to start.
function addPart(opts: string, part: string, gl = false): string {
  const clean = stripPart(opts);
  const out = clean.includes("%command%") ? `${part} ${clean}` : clean ? `${part} %command% ${clean}` : `${part} %command%`;
  return gl ? out.replace("%command%", `${GL_PART} %command%`) : out;
}

// Whether the launch options carry the limiter as this game needs it.
function hasPart(opts: string, g: { part: string; gl: boolean }): boolean {
  return opts.includes(g.part) && opts.includes(GL_PART) === g.gl;
}

// Adds or removes the limiter in the game's launch options; tells the backend. true if it worked.
async function applyLaunchOptions(appid: string, name: string, part: string, on: boolean, gl = false): Promise<boolean> {
  const shortcut = isShortcut(appid);
  const before = await readLaunchOptions(appid, shortcut);
  const next = on ? addPart(before, part, gl) : stripPart(before);
  if (!(await writeLaunchOptions(appid, shortcut, before, next, stripPart))) return false;
  await new Promise((r) => setTimeout(r, 400));
  const after = await readLaunchOptions(appid, shortcut);
  const ok = after.includes("decky-mango-limiter") === on;
  if (ok) await setAttached(appid, name, on);
  return ok;
}

// A game that should be limited gets the launch option (MangoHud loads only at game start). Steam's
// launch options are checked, not only the plugin's list: they may have been edited meanwhile.
async function ensureAttached(appid: string, name: string): Promise<Game | null> {
  let g = await getGame(appid, name);
  if (!g.enabled) return g;
  const live = await getLive(appid);
  if (live.anti_cheat && !live.anti_cheat_ok) return g;
  let opts = await readLaunchOptions(appid, isShortcut(appid));
  // Decky Smooth Frames or Decky LS limits this game with its own MangoHud: the Mango Limiter has
  // nothing to do there, so it does not go in, and an entry from before is taken out
  if (live.frame_generation_by) {
    if (opts.includes("decky-mango-limiter")) await applyLaunchOptions(appid, name, "", false);
    return await getGame(appid, name);
  }
  if (hasPart(opts, g)) {
    if (!g.attached) await setAttached(appid, name, true);
    return await getGame(appid, name);
  }
  // not set up yet and running: first see whether it draws with OpenGL
  if (!opts.includes(g.part) && !g.gl) {
    await detectOpenGL(appid, name);
    g = await getGame(appid, name);
    opts = await readLaunchOptions(appid, isShortcut(appid));
    if (hasPart(opts, g)) return g;
  }
  if (await applyLaunchOptions(appid, name, g.part, true, g.gl)) return await getGame(appid, name);
  return g;
}

// Wrappers of the other lumen-tools plugins. Left in a game's launch options by a plugin that no
// longer runs, they can keep MangoHud out of the game.
const OTHER_WRAPPERS = [
  { plugin: "smooth-frames", name: "Decky Smooth Frames", re: /\S*smooth-frames-run(?:\s+\d+)?\s*/g },
  { plugin: "ls-deck", name: "Decky LS", re: /\S*ls-deck-run(?:\s+\d+)?\s*/g },
];

// Only one lumen-tools plugin (or other frame generation tool) per game: a game that carries one of
// these in its launch options is not turned on here (turn it off there first).
const FRAME_GEN_TOOLS = [
  { match: "ls-deck-run", name: "Decky LS" },
  { match: "smooth-frames-run", name: "Decky Smooth Frames" },
  { match: "mako-run", name: "MAKO" },
  { match: "mako-launch", name: "MAKO" },
  { match: "lsfg-vk", name: "lsfg-vk" },
];
async function otherFrameGen(appid: string): Promise<string | null> {
  const opts = await readLaunchOptions(appid, isShortcut(appid)).catch(() => "");
  return FRAME_GEN_TOOLS.find((t) => opts.includes(t.match))?.name ?? null;
}

async function staleWrappers(appid: string): Promise<{ plugin: string; name: string }[]> {
  const opts = await readLaunchOptions(appid, isShortcut(appid));
  const running = await pluginsRunning();
  return OTHER_WRAPPERS.filter((w) => opts.match(w.re) && !running.includes(w.plugin)).map((w) => ({
    plugin: w.plugin,
    name: w.name,
  }));
}

async function removeWrapper(appid: string, plugin: string) {
  const w = OTHER_WRAPPERS.find((x) => x.plugin === plugin);
  if (!w) return;
  const shortcut = isShortcut(appid);
  const before = await readLaunchOptions(appid, shortcut);
  let next = before.replace(w.re, "").replace(/\s{2,}/g, " ").trim();
  if (next === "%command%") next = "";
  await writeLaunchOptions(appid, shortcut, before, next, (o) => o.replace(w.re, " "));
}

// ---------------------------------------------------------------------------------------------
// which frame rates fit which refresh rates
// ---------------------------------------------------------------------------------------------

function fits(fps: number, hz: number): boolean {
  if (fps <= 0 || hz <= 0 || fps > hz * 1.005) return false;
  const n = hz / fps;
  const r = Math.round(n);
  return r >= 1 && r <= 12 && Math.abs(n - r) / r < 0.005;
}

// The refresh rate for these frames on screen without VRR (0: none fits). The one equal to them when
// the screen has it (owner's decision, 15.12.: e.g. 60 Hz for 60 FPS, not 120): MangoHud's limiter
// keeps its own clock, and only at the same rate can the real frames be locked onto the screen's
// refreshes (at twice the rate they drift against them now and then: an uneven graph). Else the
// highest rate the frames fit (each frame waits least for the next refresh).
function fittingRefresh(fps: number, rates: number[]): number {
  const same = rates.find((hz) => Math.abs(hz - fps) < 0.5);
  if (same) return same;
  return rates.filter((hz) => fits(fps, hz)).reduce((a, b) => Math.max(a, b), 0);
}

// ---------------------------------------------------------------------------------------------
// Steam's Performance settings (… → Performance): frame limit and refresh rate
// ---------------------------------------------------------------------------------------------
// While MangoHud limits the running game, the plugin turns Steam's own frame limit off ("Disable
// Frame Limit") and sets the refresh rate the frame rate fits, in the profile Steam uses right now.
// Only on the Deck's own screen. SteamClient.System.Perf is not documented by Valve: the messages
// are built and read with Steam's own protobuf classes (CMsgSystemPerfUpdateSettings,
// CMsgSystemPerfSettings, CMsgSystemPerfSettingsPerApp, CMsgSystemPerfState), found in its code by
// their field accessors. Without them the plugin changes nothing in Steam. Every step is logged
// to the plugin's log, so a failure on a Deck can be found.

// Steam's internals. Since Steam's client update of 16.12.2026 its UI is built with Vite: many of its
// classes and stores (the performance settings messages, the client settings store) are no longer
// module exports but variables inside a module, which findModuleExport does not see. Decky Loader 4
// (@decky/ui 5) finds those with findVar; an older loader has no findVar and only needs the exports.
function findSteam(filter: (e: any) => any): any {
  try {
    const e = findModuleExport(filter);
    if (e) return e;
  } catch {
    /* next */
  }
  try {
    if (typeof findVar === "function") return findVar(filter) ?? undefined;
  } catch {
    /* not there */
  }
  return undefined;
}

type MessageClass = (new () => any) & { deserializeBinary?: (data: Uint8Array) => any };

const hasMethods = (e: any, names: string[]) => {
  try {
    return typeof e === "function" && !!e.prototype && names.every((n) => typeof e.prototype[n] === "function");
  } catch {
    return false;
  }
};

let classesAt = 0;
let classesLine = "";
let classes: { update?: MessageClass; settings?: MessageClass; perApp?: MessageClass; state?: MessageClass } | null = null;

function steamClasses() {
  if (classes && (Object.values(classes).every(Boolean) || Date.now() - classesAt < 10000)) return classes;
  classesAt = Date.now();
  const find = (names: string[]): MessageClass | undefined => {
    try {
      return findSteam((e: any) => hasMethods(e, names)) ?? undefined;
    } catch {
      return undefined;
    }
  };
  classes = {
    update: find(["set_reset_to_default", "set_settings_delta", "set_gameid"]),
    settings: find(["set_per_app", "per_app", "set_global"]),
    perApp: find(["set_fps_limit", "set_is_fps_limit_enabled", "set_display_refresh_manual_hz"]),
    state: find(["active_profile_game_id", "current_game_id", "limits", "settings"]),
  };
  const line = `Steam message classes: ${Object.entries(classes).map(([k, v]) => `${k}=${v ? "found" : "missing"}`).join(", ")}`;
  if (line !== classesLine) log((classesLine = line));
  return classes;
}

// toObject() of Steam's classes uses snake_case; camelCase is accepted too.
const pick = (o: any, snake: string) => o?.[snake] ?? o?.[snake.replace(/_([a-z])/g, (_, c) => c.toUpperCase())];

interface PerfState {
  currentGameId: string;
  profileGameId: string; // the profile Steam uses now ("0" or "": the global one)
  fpsLimitEnabled: boolean;
  hz: number; // the refresh rate Steam sets for the built-in screen (0: not reported)
  fpsLimit: number; // Steam's frame limit value (kept even while its limit is off)
  hzMin: number;
  hzMax: number;
  vrr: boolean; // VRR is on in Steam (only with a display that supports it)
}

function readState(buffer: ArrayBuffer | Uint8Array): PerfState | null {
  const State = steamClasses().state;
  if (!State?.deserializeBinary) return null;
  const obj = State.deserializeBinary(buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer)).toObject(false);
  const perApp = pick(pick(obj, "settings"), "per_app") ?? {};
  const limits = pick(obj, "limits") ?? {};
  return {
    currentGameId: String(pick(obj, "current_game_id") ?? ""),
    profileGameId: String(pick(obj, "active_profile_game_id") ?? ""),
    fpsLimitEnabled: !!pick(perApp, "is_fps_limit_enabled"),
    hz: Number(pick(perApp, "display_refresh_manual_hz") ?? 0),
    fpsLimit: Number(pick(perApp, "fps_limit") ?? 0),
    hzMin: Number(pick(limits, "display_refresh_manual_hz_min") ?? 0),
    hzMax: Number(pick(limits, "display_refresh_manual_hz_max") ?? 0),
    vrr: !!pick(perApp, "is_vrr_enabled") && pick(limits, "is_vrr_supported") !== false,
  };
}

// Steam's own store of these settings (made by Steam's Performance menu) also holds the state:
// used until Steam reports a change, since it only reports its settings when they change.
function perfStore(): any {
  const w = window as any;
  if (w.SystemPerfStore) return w.SystemPerfStore;
  try {
    return findSteam((e: any) => e?.prototype?.SetSplitScalingScaler && e?.Get)?.Get();
  } catch {
    return null;
  }
}

function stateFromStore(): PerfState | null {
  try {
    let o = perfStore()?.msgState;
    if (!o) return null;
    if (typeof o.toObject === "function") o = o.toObject(false);
    const perApp = pick(pick(o, "settings"), "per_app") ?? {};
    const limits = pick(o, "limits") ?? {};
    return {
      currentGameId: String(pick(o, "current_game_id") ?? ""),
      profileGameId: String(pick(o, "active_profile_game_id") ?? ""),
      fpsLimitEnabled: !!pick(perApp, "is_fps_limit_enabled"),
      hz: Number(pick(perApp, "display_refresh_manual_hz") ?? 0),
      fpsLimit: Number(pick(perApp, "fps_limit") ?? 0),
      hzMin: Number(pick(limits, "display_refresh_manual_hz_min") ?? 0),
      hzMax: Number(pick(limits, "display_refresh_manual_hz_max") ?? 0),
      vrr: !!pick(perApp, "is_vrr_enabled") && pick(limits, "is_vrr_supported") !== false,
    };
  } catch {
    return null;
  }
}

// Names of the methods an object offers (for the log: Steam renames things between versions).
function methodNames(o: any, re: RegExp): string {
  const out = new Set<string>();
  for (let p = o; p && p !== Object.prototype; p = Object.getPrototypeOf(p))
    for (const n of Object.getOwnPropertyNames(p)) {
      try {
        if (re.test(n) && typeof o[n] === "function") out.add(n);
      } catch {
        /* getter that throws */
      }
    }
  return [...out].sort().join(",") || "none";
}

let loggedSteamApi = false;
let lastTarget = "";
let lastSent = 0;
let pendingLimit = 0;
let waitLogged = "";

// Steam's game id of a running app: the app id for Steam games, a 64-bit id for non-Steam shortcuts.
function isRunningGame(gameId: string, appid: string): boolean {
  if (!gameId || gameId === "0") return false;
  if (gameId === appid) return true;
  try {
    return BigInt(gameId) === ((BigInt(appid) << 32n) | 0x02000000n);
  } catch {
    return false;
  }
}
let pendingSince = 0;
let zeroApp = ""; // the game the plugin reports no limit for, since zeroSince
let zeroSince = 0;

// Fills per_app of an update: Steam's frame limit off and the refresh rate. False if a setter is missing.
function fillPerApp(perApp: any, hz: number): boolean {
  if (typeof perApp?.set_is_fps_limit_enabled !== "function") return false;
  perApp.set_is_fps_limit_enabled(false);
  if (hz > 0) {
    if (typeof perApp.set_display_refresh_manual_hz !== "function") return false;
    perApp.set_display_refresh_manual_hz(hz);
  }
  return true;
}

// CMsgSystemPerfUpdateSettings { gameid, settings_delta { per_app { is_fps_limit_enabled = false,
// display_refresh_manual_hz = hz } } }, as base64 like Steam's own menu sends it. null: not possible.
// First through Steam's own store (as its Performance menu does), else with its message classes.
function buildUpdate(gameId: string, hz: number): string | null {
  const store = perfStore();
  if (!loggedSteamApi) {
    loggedSteamApi = true;
    log(`Perf store: ${store ? methodNames(store, /^[A-Z]/) : "missing"}`);
  }
  if (typeof store?.CreateSettingsUpdateRequest === "function") {
    const req = store.CreateSettingsUpdateRequest(gameId);
    const delta = typeof req?.settings_delta === "function" ? req.settings_delta(true) : null;
    const perApp = typeof delta?.per_app === "function" ? delta.per_app(true) : null;
    log(`Store request: ${methodNames(req, /^set_/)} | per_app: ${perApp ? methodNames(perApp, /^set_/) : "missing"}`);
    if (perApp && fillPerApp(perApp, hz) && typeof req.serializeBase64String === "function")
      return req.serializeBase64String();
  }
  const { settings: Settings } = steamClasses();
  const Update = findSteam((e: any) => hasMethods(e, ["set_gameid", "settings_delta"]));
  if (!Update || !Settings) {
    log(`No way to build the message (update class ${Update ? "found" : "missing"})`);
    return null;
  }
  const msg = new Update();
  msg.set_gameid(gameId);
  const delta = msg.settings_delta(true) ?? (() => {
    const st = new Settings();
    msg.set_settings_delta(st);
    return st;
  })();
  const perApp = delta.per_app(true);
  log(`Class request: ${methodNames(msg, /^set_/)} | per_app: ${methodNames(perApp, /^set_/)}`);
  if (!fillPerApp(perApp, hz)) return null;
  if (typeof msg.serializeBase64String === "function") return msg.serializeBase64String();
  const bin: Uint8Array = msg.serializeBinary();
  return btoa(String.fromCharCode(...bin));
}

// The rates gamescope really sets when asked for them. Steam's refresh rate and gamescopectl
// debug_set_fps_limit both hand gamescope an "app refresh cycle", and gamescope then takes the
// highest rate of the panel that is a multiple of it (_update_app_target_refresh_cycle in
// steamcompmgr.cpp). Asked for 60 Hz, a screen that also has 120 Hz runs at 120 (seen on the
// Legion Go S: 60 asked, gamescope reported 120). So a rate with a multiple in the list can't be set.
function settableRates(rates: number[]): number[] {
  return rates.filter((r) => !rates.some((x) => x > r && x % r === 0));
}

// The built-in screen's refresh rates: the ones gamescope can really switch it to (the backend reads
// gamescope's list for the panel), within the range Steam reports, without the ones gamescope
// turns into a multiple (settableRates). Steam's report is only a range, the screen may have gaps:
// the Legion Go S has 52-70 and 102-120 Hz. A rate in a gap (80 Hz) left the screen at its lowest one
// (52 Hz).
function builtinRates(s: { hzMin: number; hzMax: number } | null | undefined, listed: number[]): number[] {
  const lo = s?.hzMin || 0;
  const hi = s?.hzMax || 0;
  const steam = lo > 0 && hi >= lo ? Array.from({ length: hi - lo + 1 }, (_, i) => lo + i) : [];
  if (listed.length === 0) return settableRates(steam);
  if (steam.length === 0) return settableRates(listed);
  const inside = listed.filter((r) => r >= lo && r <= hi);
  return settableRates(inside.length > 0 ? inside : listed);
}

let perfState: PerfState | null = null;
const perfListeners = new Set<() => void>();
let perfReg: { unregister?: () => void } | null = null;
let steamTimer: number | null = null;
let lastApplied = ""; // what was last sent to Steam (game, profile, limit, refresh rate)
let steamNote = ""; // what Steam holds after the plugin's change, for the panel
let steamProblem = ""; // why the plugin could not set it
let fallbackRates: number[] = [];

function perfApi(): any {
  return (window as any).SteamClient?.System?.Perf;
}

function notifyPerf() {
  perfListeners.forEach((f) => f());
}

// The plugin changes Steam's performance settings only in the running game's own profile, never
// in Steam's global one (owner's decision, 1.1.3). Steam's setters write to the profile Steam reports
// as active, and right after a game starts that is still the global one: the game's own profile
// takes a few seconds to load. Before, the plugin wrote then and changed the global profile, and
// putting the global one back afterwards went wrong (values read too late, the wrong profile).
// Now the plugin turns on the game's own profile ("Use per-game profile", as Steam's menu does) and
// writes nothing until Steam reports that profile as active. Steam switches its quick menu settings
// with the profile as well, so when the game ends Steam is back on its global profile, untouched.
let session: { appid: string } | null = null;

// Games whose own profile the plugin changed (kept in Steam's browser storage): when such a game
// runs without the plugin's limit, Steam's frame limit is turned back on in that profile.
const TOUCHED_KEY = "mango-limiter-steam-touched";

function touchedGames(): string[] {
  try {
    const v = JSON.parse(window.localStorage.getItem(TOUCHED_KEY) || "[]");
    return Array.isArray(v) ? v.map(String) : [];
  } catch {
    return [];
  }
}

function setTouched(appid: string, on: boolean) {
  const games = new Set(touchedGames());
  if (on === games.has(appid)) return;
  if (on) games.add(appid);
  else games.delete(appid);
  try {
    window.localStorage.setItem(TOUCHED_KEY, JSON.stringify([...games]));
  } catch {
    /* without storage Steam's limit is not turned back on by itself */
  }
}

// Steam's global profile (no game, or a game without its own profile; without a game Steam reports
// itself, game 769) or the running game's own profile.
const isGlobalProfile = (profile: string) => !profile || profile === "0" || profile === "769";
const isOwnProfile = (s: PerfState | null) => !!s && !isGlobalProfile(s.profileGameId) && s.profileGameId === s.currentGameId;

let profileAskedFor = "";
let profileAskedAt = 0;

// Turns on the running game's own profile, like the switch in Steam's menu. At most every 5 s.
function askOwnProfile(appid: string) {
  if (profileAskedFor === appid && Date.now() - profileAskedAt < 5000) return;
  const first = profileAskedFor !== appid;
  profileAskedFor = appid;
  profileAskedAt = Date.now();
  const store = perfStore();
  try {
    if (store) feedStore(store);
    if (typeof store?.SetGameSpecificProfileEnabled === "function" && isRunningGame(storeGame(store).game, appid)) {
      store.SetGameSpecificProfileEnabled(true);
      log(`Game ${appid}: ${first ? "turning on" : "still waiting for"} its own Steam profile (Steam uses profile ${perfState?.profileGameId || "global"})`);
      return;
    }
    // without the store's setter: the same message, with the running game's id
    const req = store?.CreateSettingsUpdateRequest?.(perfState?.currentGameId);
    const perApp = req?.settings_delta?.(true)?.per_app?.(true);
    if (perApp && typeof perApp.set_is_game_perf_profile_enabled === "function") {
      perApp.set_is_game_perf_profile_enabled(true);
      perfApi()?.UpdateSettings?.(req.serializeBase64String());
      log(`Game ${appid}: own Steam profile turned on by message`);
    } else if (first) {
      log(`Game ${appid}: Steam's switch for an own profile was not found; Steam is left as it is`);
    }
  } catch (e) {
    log(`Turning on the game's own profile failed: ${e}`);
  }
}

// The plugin no longer sets Steam for the game. Steam's global profile was never changed: nothing
// to put back there.
function restoreSteam() {
  session = null;
}

// A game whose own profile the plugin changed runs without the plugin's limit: Steam's own frame
// limit is turned back on in that profile, at the screen's highest rate ("Disable Frame Limit" off,
// highest refresh rate), as Steam has it by default. Only in the game's own profile.
function steamDefaultsInGame(appid: string, external: boolean) {
  if (!touchedGames().includes(appid) || external) return;
  if (!perfState || !isRunningGame(perfState.currentGameId, appid)) perfState = stateFromStore() ?? perfState;
  const s = perfState;
  if (!s || !isRunningGame(s.currentGameId, appid) || !isOwnProfile(s)) return;
  const all = builtinRates(s, fallbackRates);
  const max = all.length > 0 ? all[all.length - 1] : s.hzMax;
  if (max <= 0) return;
  const store = perfStore();
  if (!store || typeof store.SetFPSLimitEnabled !== "function") return;
  feedStore(store);
  const st = storeGame(store);
  if (!isRunningGame(st.game, appid) || st.profile !== s.profileGameId) return;
  const done: string[] = [];
  const c = clientSettings();
  if (c) {
    const fit = (name: string, value: boolean | number) => {
      if (c[name] !== undefined && c[name] !== value && writeClientSetting(name, value)) done.push(`${name} ${c[name]} -> ${value}`);
    };
    fit("gamescope_disable_framelimit", false);
    fit("gamescope_app_target_framerate", max);
    fit("gamescope_display_refresh_rate", max); // also with VRR: the highest
  }
  try {
    if (typeof store.SetFPSLimit === "function" && s.fpsLimit !== max) {
      store.SetFPSLimit(false, max);
      done.push(`frame limit ${s.fpsLimit} -> ${max}`);
    }
    if (typeof store.SetDisplayRefreshRateManualHz === "function" && s.hz > 0 && s.hz !== max) {
      store.SetDisplayRefreshRateManualHz(false, max);
      done.push(`refresh rate ${s.hz} -> ${max} Hz`);
    }
    if (!s.fpsLimitEnabled) {
      store.SetFPSLimitEnabled(true);
      done.push("Steam's frame limit on");
    }
  } catch (e) {
    log(`Steam's defaults in the game's profile failed: ${e}`);
    return;
  }
  enforceGamescope(max).catch(() => {});
  setTouched(appid, false);
  log(`Game ${appid} runs without the plugin's limit: Steam's defaults in its own profile (${max} Hz): ${done.join(", ") || "already set"}`);
}

function clearSteam(appid = "", external = false) {
  restoreSteam();
  if (appid) steamDefaultsInGame(appid, external);
  lastApplied = "";
  if (steamNote || steamProblem) {
    steamNote = "";
    steamProblem = "";
    notifyPerf();
  }
}

// Whether Steam holds what the plugin set, for the note in the panel. Steam's quick menu settings count
// first (what its Performance menu shows). A refresh rate Steam does not report (0) is no mismatch: seen on
// a Legion Go S after turning VRR off in a running game, where Steam had taken everything (limit off,
// 120 Hz in its menu) and the panel still said "Steam did not take it".
let lastHolds = "";
function readSteam(hz: number) {
  const s = perfState;
  const c = clientSettings();
  const menuHz = Number(c?.gamescope_display_refresh_rate ?? 0);
  const limitOn = c?.gamescope_disable_framelimit === false || !!s?.fpsLimitEnabled;
  const reported = [menuHz, s?.hz ?? 0].filter((v) => v > 0);
  const hzWrong = hz > 0 && reported.length > 0 && !reported.includes(hz);
  const was = steamNote + steamProblem;
  if (limitOn || hzWrong) {
    steamNote = "";
    steamProblem = `Steam did not take it (frame limit ${limitOn ? "on" : "off"}${reported.length > 0 ? `, ${reported[0]} Hz` : ""}).`;
  } else {
    const shown = hz || reported[0] || 0;
    steamNote = `Steam: frame limit off${shown > 0 ? `, ${shown} Hz` : ""}`;
    steamProblem = "";
  }
  const line = `${limitOn || hzWrong ? "Steam kept" : "Steam holds"}: limit ${limitOn ? "on" : "off"}, menu ${menuHz || "?"} Hz, state ${s?.hz || "?"} Hz, wanted ${hz || "-"} Hz (profile ${s?.profileGameId ?? "?"}, VRR ${s?.vrr ? "on" : "off"})`;
  if (line !== lastHolds) log((lastHolds = line));
  if (steamNote + steamProblem !== was) notifyPerf();
}

// After a change (Steam's state arrives through RegisterForStateChanges).
function checkSteam(hz: number) {
  window.setTimeout(() => {
    gamescopeState()
      .then((g) => log(`gamescope: asked ${g.refresh ?? "not set"} Hz, screen runs at ${g.output ?? "?"} Hz, frame limit ${g.fps_limit ?? "not set"}`))
      .catch(() => {});
    if (session) readSteam(hz);
  }, 1500);
}

// Called every 2 s and after each change: makes Steam's settings fit the running game's limit.
async function syncSteam() {
  const app = currentApp();
  const api = perfApi();
  if (!app || !api?.UpdateSettings) return clearSteam();
  let t: { limit: number; auto: boolean; external: boolean };
  try {
    t = await steamTarget(app.appid);
  } catch {
    return;
  }
  const tk = `${app.appid}|${t.limit}|${t.auto}|${t.external}`;
  if (tk !== lastTarget) {
    lastTarget = tk;
    log(`Game ${app.appid}: limit ${t.limit} (0: MangoHud not loaded or no limit), auto ${t.auto}, external ${t.external}`);
  }
  if (!perfState) perfState = stateFromStore();
  // Right after a game start the plugin does not see the game yet (0 for a few seconds): Steam's
  // defaults (its frame limit on) only once it stays without the plugin's limit for 10 s.
  if (t.limit > 0) zeroApp = "";
  else if (zeroApp !== app.appid) {
    zeroApp = app.appid;
    zeroSince = Date.now();
  }
  // The switch "Set Steam's refresh rate" (t.auto) is only about the refresh rate: Steam's frame limit
  // is kept off while the plugin limits, also with the switch off. Before, switching it off even turned
  // Steam's limit back on.
  if ((t.external && !perfState?.vrr) || t.limit <= 0)
    return clearSteam(t.limit > 0 || Date.now() - zeroSince >= 10000 ? app.appid : "", t.external);
  // while the slider moves, wait until the frame rate stays the same for 1.5 s
  if (t.limit !== pendingLimit) {
    pendingLimit = t.limit;
    pendingSince = Date.now();
  }
  if (Date.now() - pendingSince < 1500) {
    window.setTimeout(() => syncSteam().catch(() => {}), 1600);
    return;
  }
  if (!perfState) perfState = stateFromStore();
  const rates = builtinRates(perfState, fallbackRates);
  // Without VRR: the highest refresh rate the frames on screen fit (even pacing). With VRR the screen
  // follows the frame rate up to its refresh rate, so it stays at the highest one (built-in screen).
  // Left alone, Steam kept its last value there, also its lowest (seen on a Legion Go S: 48 Hz with
  // VRR on); Steam also hands gamescope its frame limit value as the refresh cycle while its limit
  // is off. An external display's refresh rate is never changed.
  // Frames that fit no refresh rate (e.g. more than the screen shows): the highest one too. Before,
  // the plugin then set nothing and Steam kept its last value, also its lowest (Legion Go S, 48 Hz).
  const maxHz = rates.length > 0 ? rates[rates.length - 1] : 0;
  // With the switch off and no VRR the refresh rate is the user's (0: left alone). With VRR the switch
  // has no say (it is greyed out): there is nothing to fit.
  const hz = t.external ? 0 : perfState?.vrr ? maxHz : t.auto ? fittingRefresh(t.limit, rates) || maxHz : 0;
  // A game started (or another one)
  if (session && session.appid !== app.appid) restoreSteam();
  session ??= { appid: app.appid };
  // Steam's state must be the running game's (right after a start it can still be Steam's own,
  // game 769). Steam reports it within seconds.
  if (!perfState || !isRunningGame(perfState.currentGameId, app.appid)) {
    const fresh = stateFromStore(); // Steam's own copy, in case its last report was missed
    if (fresh) perfState = fresh;
  }
  if (!perfState || !isRunningGame(perfState.currentGameId, app.appid)) {
    if (waitLogged !== app.appid) {
      waitLogged = app.appid;
      log(`Waiting for Steam's state of game ${app.appid} (it reports game ${perfState?.currentGameId || "none"})`);
    }
    return;
  }
  // Only the game's own profile is changed, never Steam's global one: until Steam reports the game's
  // own profile as active (it loads a few seconds after the start), the plugin turns it on and
  // writes nothing.
  if (!isOwnProfile(perfState)) {
    askOwnProfile(app.appid);
    lastApplied = "";
    return;
  }
  setTouched(app.appid, true);
  // Steam's quick menu settings (Steam switches them with the profile) and gamescope (what really
  // reaches the screen): checked on every round, set only where they differ
  {
    const changed = fitClientSettings(hz);
    if (changed.length) log(`Steam's quick menu settings (profile of game ${app.appid}): ${changed.join(", ")}`);
    enforceGamescope(hz).catch(() => {});
  }
  const profile = perfState.profileGameId;
  const key = `${app.appid}|${profile}|${t.limit}|${hz}`;
  // Sent once per game, profile, limit and refresh rate, and again whenever Steam's frame limit is
  // turned on or the refresh rate changed in Steam (at most every 5 s, in case Steam refuses).
  const drift =
    !!perfState &&
    (perfState.fpsLimitEnabled || (hz > 0 && perfState.hz > 0 && perfState.hz !== hz) || (hz > 0 && perfState.fpsLimit > 0 && perfState.fpsLimit !== hz));
  const back = key === lastApplied && drift && Date.now() - lastSent > 5000;
  if (key === lastApplied && !back) {
    // checked again on every round, so a note never stays after Steam's settings changed (e.g. VRR off)
    if (Date.now() - lastSent > 2000) readSteam(hz);
    return;
  }
  const sendHz = hz;
  if (back) log(`Steam changed (frame limit ${perfState!.fpsLimitEnabled ? "on" : "off"}, ${perfState!.hz} Hz): setting it again`);
  lastApplied = key;
  lastSent = Date.now();
  log(`State: ${perfState ? JSON.stringify(perfState) : "none yet"} -> profile ${profile}, ${t.limit} FPS, ${hz} Hz`);
  // Like Steam's own Performance menu: through its store's setters. They pick the profile Steam
  // uses (here always the game's own one) and make Steam apply the change (the screen switches modes), which a
  // settings message alone did not (Steam reported it, but the screen and the menu stayed). The
  // store must know the running game first: it is fed Steam's latest report.
  const store = perfStore();
  if (typeof store?.SetFPSLimitEnabled === "function" && typeof store?.SetDisplayRefreshRateManualHz === "function") {
    feedStore(store);
    const st = storeGame(store);
    log(`Store knows game ${st.game} profile ${st.profile}`);
    // the store's setters write to the profile the store knows as active: it must be the game's own
    if (isRunningGame(st.game, app.appid) && st.profile === profile) {
      try {
        // exactly as Steam's menu: one change per message; the refresh rate setter takes
        // (external display?, Hz), and the plugin only sets the Deck's own screen
        if (perfState.fpsLimitEnabled) store.SetFPSLimitEnabled(false);
        if (sendHz > 0 && perfState.hz !== sendHz) store.SetDisplayRefreshRateManualHz(false, sendHz);
        // Steam hands gamescope its frame limit value as the game's refresh cycle even while its
        // limit is off (seen on the Deck: 40 stayed, the screen and Steam's quick menu showed 40 Hz).
        // At the refresh rate it never limits below MangoHud, and the menu shows the right rate.
        if (sendHz > 0 && perfState.fpsLimit !== sendHz && typeof store.SetFPSLimit === "function")
          store.SetFPSLimit(false, sendHz);
        log(`Store (frame limit value ${perfState.fpsLimit} -> ${sendHz || "unchanged"}): ${perfState.fpsLimitEnabled ? "SetFPSLimitEnabled(false) " : ""}${sendHz > 0 && perfState.hz !== sendHz ? `SetDisplayRefreshRateManualHz(false, ${sendHz})` : "nothing to change"}`);
        checkSteam(sendHz);
        return;
      } catch (e) {
        log(`Store setters failed: ${e}; sending a settings message instead`);
      }
    } else {
      lastApplied = ""; // try again when the store knows the game
      return;
    }
  }
  let msg: string | null = null;
  try {
    msg = buildUpdate(profile, sendHz);
  } catch (e) {
    log(`Building Steam's message failed: ${e}`);
  }
  if (!msg) {
    log("Nothing sent: the message could not be built");
    steamNote = "";
    steamProblem = "This Steam version does not let the plugin set it: set it by hand.";
    notifyPerf();
    return;
  }
  log(`UpdateSettings profile ${profile} (game ${app.appid}): limit off, ${hz} Hz -> ${msg}`);
  try {
    await api.UpdateSettings(msg);
  } catch (e) {
    log(`UpdateSettings failed: ${e}`);
    steamProblem = "Steam refused the change: set it by hand.";
    notifyPerf();
    return;
  }
  checkSteam(sendHz);
}

let lastStateRaw: ArrayBuffer | null = null;
let lastStateLine = "";

// Steam's quick menu (… → Performance) on current SteamOS works from Steam client settings, not
// from the performance settings above: "Disable Frame Limit" is gamescope_disable_framelimit and,
// with it on, "Refresh Rate" is gamescope_display_refresh_rate (Steam passes both on to gamescope).
// Source: Steam's settings store (CMsgClientSettings, written through SteamClient.Settings.SetSetting).
let settingsStoreCache: any = null;
const settingsClassCache = new Map<string, any>();

function clientSettings(): any {
  try {
    settingsStoreCache ??= findSteam((e: any) => e?.clientSettings !== undefined && typeof e?.IsDeferred === "function");
    return settingsStoreCache?.clientSettings ?? null;
  } catch {
    return null;
  }
}

function writeClientSetting(name: string, value: boolean | number): boolean {
  try {
    if (!settingsClassCache.get(name))
      settingsClassCache.set(
        name,
        findSteam((e: any) => typeof e?.fromObject === "function" && typeof e?.prototype?.[`set_${name}`] === "function"),
      );
    const Cls = settingsClassCache.get(name);
    if (!Cls) {
      log(`Steam's settings message has no ${name}`);
      return false;
    }
    const msg = Cls.fromObject({ [name]: value });
    const b64 =
      typeof msg.serializeBase64String === "function"
        ? msg.serializeBase64String()
        : btoa(String.fromCharCode(...(msg.serializeBinary() as Uint8Array)));
    (window as any).SteamClient?.Settings?.SetSetting?.(b64);
    return true;
  } catch (e) {
    log(`Setting ${name} failed: ${e}`);
    return false;
  }
}

// Makes Steam's quick menu settings fit: its frame limit off and the refresh rate (0: leave it).
// Returns what was changed.
function fitClientSettings(hz: number): string[] {
  const c = clientSettings();
  if (!c) return [];
  const done: string[] = [];
  const write = (name: string, value: boolean | number): boolean => {
    return writeClientSetting(name, value);
  };
  if (c.gamescope_disable_framelimit !== true && write("gamescope_disable_framelimit", true))
    done.push("Disable Frame Limit on");
  if (hz > 0 && c.gamescope_display_refresh_rate !== hz && write("gamescope_display_refresh_rate", hz))
    done.push(`Refresh Rate ${c.gamescope_display_refresh_rate} -> ${hz}`);
  // Steam also hands this one to gamescope; a low value left there pulled the screen down
  if (hz > 0 && c.gamescope_app_target_framerate !== undefined && c.gamescope_app_target_framerate !== hz &&
      write("gamescope_app_target_framerate", hz))
    done.push(`Frame rate target ${c.gamescope_app_target_framerate} -> ${hz}`);
  return done;
}


// The game and profile Steam's store knows (its menu works from them).
function storeGame(store: any): { game: string; profile: string } {
  try {
    let o = store?.msgState;
    if (o && typeof o.toObject === "function") o = o.toObject(false);
    return { game: String(pick(o, "current_game_id") ?? ""), profile: String(pick(o, "active_profile_game_id") ?? "") };
  } catch {
    return { game: "", profile: "" };
  }
}

// Steam creates its store lazily, and it may have missed Steam's reports: hand it the latest one
// through its own handler, so its setters work on the running game's profile.
function feedStore(store: any) {
  if (!lastStateRaw || typeof store?.OnStateChanged !== "function" || !perfState) return;
  if (storeGame(store).game === perfState.currentGameId) return;
  try {
    store.OnStateChanged(lastStateRaw);
    log(`Store updated with Steam's report (game ${perfState.currentGameId})`);
  } catch (e) {
    log(`Updating the store failed: ${e}`);
  }
}

function startSteamSync(rates: number[]) {
  try {
    window.localStorage.removeItem("mango-limiter-steam-session"); // up to 1.1.2: values to put back
  } catch {
    /* nothing */
  }
  fallbackRates = rates;
  perfStore(); // let Steam create its store now, so it follows Steam's reports from the start
  const api = perfApi();
  try {
    perfReg =
      api?.RegisterForStateChanges?.((data: ArrayBuffer) => {
        try {
          // Steam's quick menu shows the refresh rate from its store, and Steam may hand its reports
          // to only one listener: the plugin's registration can take them away from the store
          // (seen on the Deck: the menu stayed at 40 Hz while Steam reported 45, 60, 57 Hz).
          // So every report is passed on to the store.
          try {
            perfStore()?.OnStateChanged?.(data);
          } catch {
            /* the store reads the next one */
          }
          const s = readState(data);
          if (s) {
            lastStateRaw = data;
            const line = `game ${s.currentGameId} profile ${s.profileGameId} limit ${s.fpsLimitEnabled ? "on" : "off"} (value ${s.fpsLimit}) ${s.hz} Hz`;
            if (line !== lastStateLine) {
              lastStateLine = line;
              log(`Steam reports: ${line}`);
            }
            perfState = s;
            notifyPerf();
            syncSteam().catch(() => {});
          }
        } catch (e) {
          log(`Reading Steam's state failed: ${e}`);
        }
      }) ?? null;
  } catch {
    perfReg = null;
  }
  steamTimer = window.setInterval(() => syncSteam().catch(() => {}), 2000);
}

function stopSteamSync() {
  restoreSteam();
  perfReg?.unregister?.();
  perfReg = null;
  // give Steam's store its own registration back
  try {
    const store = perfStore();
    if (store?.OnStateChanged) perfApi()?.RegisterForStateChanges?.(store.OnStateChanged);
  } catch {
    /* Steam's menu re-reads its state on the next change */
  }
  if (steamTimer) window.clearInterval(steamTimer);
  steamTimer = null;
}

// The refresh rates of the built-in screen as Steam reports them (any SteamOS device, e.g. a
// 120 Hz handheld), else `fallback`: the backend's, read from the display itself. On an external
// display (dock, TV, Steam Machine) always the backend's: the refresh rate it runs at now.
function screenRates(fallback: number[], external = false): number[] {
  if (external && fallback.length > 0) return fallback;
  return builtinRates(perfState ?? stateFromStore(), fallback);
}

function useSteamNote(): { note: string; problem: string; vrr: boolean } {
  const [, set] = useState(0);
  useEffect(() => {
    const f = () => set((n) => n + 1);
    perfListeners.add(f);
    return () => {
      perfListeners.delete(f);
    };
  }, []);
  return { note: steamNote, problem: steamProblem, vrr: !!(perfState ?? stateFromStore())?.vrr };
}

// ---------------------------------------------------------------------------------------------
// UI
// ---------------------------------------------------------------------------------------------

const TONE = { green: "#5ba32b", yellow: "#d6a01d", red: "#d9453a", grey: "#8b929a" };

function Note({ children, color }: { children: React.ReactNode; color?: string }) {
  return <div style={{ fontSize: "12px", lineHeight: "16px", color: color ?? "#b8bcbf", padding: "2px 0" }}>{children}</div>;
}

// A box the user must not miss.
function Warning({ tone, title, children }: { tone: "red" | "yellow"; title: string; children?: React.ReactNode }) {
  return (
    <div
      style={{
        border: `2px solid ${TONE[tone]}`,
        background: tone === "red" ? "rgba(217, 69, 58, 0.18)" : "rgba(214, 160, 29, 0.18)",
        borderRadius: "6px",
        padding: "8px 10px",
        margin: "4px 0",
      }}
    >
      <div style={{ fontSize: "14px", fontWeight: 700, color: "#ffffff", marginBottom: "4px" }}>⚠ {title}</div>
      <div style={{ fontSize: "12px", lineHeight: "16px", color: "#e6e8ea" }}>{children}</div>
    </div>
  );
}

// Steam's own frame limit must be off; Steam sets only the refresh rate (the box names the ones that fit).
function SteamLimitHint({ fps, rates }: { fps: number; rates: number[] }) {
  const fitting = rates.filter((r) => fits(fps, r)).sort((a, b) => b - a).slice(0, 2);
  return (
    <Warning tone="yellow" title="Turn off Steam's frame limit">
      Open … → Performance and turn on <b>Disable Frame Limit</b>: two limiters work against each other. Turn off the game's
      own frame limit as well.{" "}
      {fitting.length > 0
        ? `In Steam's Performance menu set only the Refresh Rate: ${fitting.join(" or ")} Hz for ${fps} FPS.`
        : `${fps} FPS fit none of the screen's refresh rates, so frames can't look even: choose another frame rate.`}
    </Warning>
  );
}

// Steam's frame limit and refresh rate: set by the plugin (auto), or a hint to set them by hand.
function SteamPart({ fps, rates, auto, external, note, problem, vrr }: { fps: number; rates: number[]; auto: boolean; external: boolean; note: string; problem: string; vrr?: boolean }) {
  const hz = fittingRefresh(fps, rates);
  if (vrr)
    return (
      <Note color={TONE.green}>
        VRR is on: the screen follows the frame rate, so any frame rate looks even.{" "}
        {`The plugin keeps Steam's frame limit off${external ? "" : " and the refresh rate at its highest"}.`}
      </Note>
    );
  if (external) return <SteamLimitHint fps={fps} rates={rates} />;
  if (problem)
    return (
      <>
        <Note color={TONE.yellow}>{problem}</Note>
        <SteamLimitHint fps={fps} rates={rates} />
      </>
    );
  // the switch is off: the plugin only keeps Steam's frame limit off, the refresh rate is set by hand
  if (!auto) {
    const fitting = rates.filter((r) => fits(fps, r)).sort((a, b) => b - a).slice(0, 2);
    return (
      <Note color={TONE.green}>
        The plugin keeps Steam's frame limit off. You set the refresh rate yourself (… → Performance)
        {fitting.length > 0 ? `: ${fitting.join(" or ")} Hz fit ${fps} FPS.` : "."}
      </Note>
    );
  }
  if (rates.length === 0)
    return <Note>The screen's refresh rates could not be read yet.</Note>;
  if (hz === 0)
    return (
      <Warning tone="yellow" title={`${fps} FPS fit none of the refresh rates`}>
        Without VRR, frames only look even when the refresh rate is a multiple of the frame rate. Choose another
        frame rate. Steam's frame limit is turned off and the screen stays at its highest refresh rate.
      </Warning>
    );
  return (
    <Note color={TONE.green}>
      {note
        ? `${note}, kept by the plugin while the game is limited.`
        : `While a game is limited, the plugin turns Steam's frame limit off and sets ${hz} Hz for ${fps} FPS.`}
    </Note>
  );
}

const METHOD_OPTIONS = [
  { data: "early" as Method, label: "Early – smoothest" },
  { data: "late" as Method, label: "Late – lowest latency" },
];

// Games with anti-cheat the user allowed (in any lumen-tools plugin): one button ignores them all again.
function AntiCheatReset() {
  const [count, setCount] = useState(0);
  useEffect(() => {
    antiCheatAllowedCount().then(setCount).catch(() => {});
  }, []);
  if (count === 0) return null;
  return (
    <PanelSection title="Anti-Cheat">
      <PanelSectionRow>
        <Note>
          {count === 1 ? "1 game with anti-cheat is" : `${count} games with anti-cheat are`} allowed, at your own risk (also in
          the other lumen-tools plugins).
        </Note>
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem layout="below" onClick={() => resetAntiCheat().then(() => setCount(0))}>
          Ignore all anti-cheat games again
        </ButtonItem>
      </PanelSectionRow>
    </PanelSection>
  );
}

// Deletes one game's profile: its settings and launch option go, the limiter is off for it.
async function deleteProfileOf(appid: string, name: string): Promise<string | null> {
  const opts = await readLaunchOptions(appid, isShortcut(appid));
  if (opts.includes("decky-mango-limiter") && !(await applyLaunchOptions(appid, name, "", false)))
    return "could not change the launch options.";
  await deleteGame(appid);
  syncSteam().catch(() => {});
  return null;
}

async function deleteTextFor(appid: string, name: string): Promise<string> {
  const live = await getLive(appid).catch(() => null);
  return (
    `The settings of ${name} are deleted and the Mango Limiter is turned off for it` +
    (live?.running ? " now. The game keeps running. " : ". ") +
    "Turned on again, it starts from your default profile."
  );
}

// Every game's settings and launch option go (uninstalled games too).
function DeleteEverywhere({ onDone }: { onDone?: () => void }) {
  const [busy, setBusy] = useState(false);
  const working = useRef(false);
  const [games, setGames] = useState<Record<string, string>>({});
  const load = async () => {
    const all = await attachedGames(false);
    for (const p of await getProfiles()) all[p.appid] = p.name || all[p.appid] || "";
    setGames(all);
    return all;
  };
  useEffect(() => {
    load().catch(() => {});
  }, []);
  const none = Object.keys(games).length === 0;
  return (
    <PanelSection>
      <PanelSectionRow>
        <ButtonItem
          layout="below"
          description="Deletes every game's settings and launch options. Your default profile stays. Do this before uninstalling the plugin."
          onClick={() => {
            // not disabled while it works or when there is nothing to do: a disabled button loses the
            // focus, and Steam then gives the press to another control; a press then does nothing
            if (working.current || none) return;
            askDelete(
              "Delete all game profiles?",
              "The settings of all games are deleted and the Mango Limiter is turned off for them. Your default profile stays.",
              async () => {
                if (working.current) return;
                working.current = true;
                setBusy(true);
                for (const [appid, name] of Object.entries(await load().catch(() => games))) {
                  try {
                    await applyLaunchOptions(appid, name, "", false);
                  } catch {
                    /* the game may be uninstalled: delete its profile anyway */
                  }
                  await deleteGame(appid).catch(() => {});
                }
                toaster.toast({ title: "Decky Mango Limiter", body: "All game profiles deleted." });
                await load().catch(() => {});
                working.current = false;
                setBusy(false);
                syncSteam().catch(() => {});
                onDone?.();
              },
            );
          }}
        >
          {busy ? "Deleting…" : none ? "No game profiles" : "Delete all game profiles"}
        </ButtonItem>
      </PanelSectionRow>
    </PanelSection>
  );
}

// The default profile, edited while no game runs: a game without its own profile takes it when it
// starts, and that copy is the game's own from then on.
function DefaultProfile({ maxFps, snap }: { maxFps: number; snap: (v: number, prev: number) => number }) {
  const [d, setD] = useState<DefaultSettings | null>(null);
  const timer = useRef<number | null>(null);
  useEffect(() => {
    getDefaultProfile().then(setD).catch(() => {});
  }, []);
  if (!d) return null;
  const save = (next: DefaultSettings, now = false) => {
    setD(next);
    if (timer.current) window.clearTimeout(timer.current);
    const send = () => setDefaultProfile(next.fps, next.method).catch(() => {});
    if (now) send();
    else timer.current = window.setTimeout(send, 300);
  };
  const fps = Math.min(d.fps ?? maxFps, maxFps);
  return (
    <PanelSection title="Default profile">
      <PanelSectionRow>
        <Note>
          A game without its own profile takes these settings when it starts. From then on they are that game&apos;s own
          profile. Changes here do not touch games that already have a profile.
        </Note>
      </PanelSectionRow>
      <PanelSectionRow>
        <SliderField
          label="Frame rate"
          description={d.fps === null ? "The screen's highest refresh rate." : undefined}
          value={fps}
          min={20}
          max={maxFps}
          step={1}
          showValue
          onChange={(v: number) => {
            const to = snap(v, fps);
            // the top of the slider: always the highest refresh rate, also of another screen
            save({ ...d, fps: to >= maxFps ? null : to });
          }}
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <DropdownItem
          label="Method"
          rgOptions={METHOD_OPTIONS}
          selectedOption={d.method}
          onChange={(o: { data: Method }) => save({ ...d, method: o.data }, true)}
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem layout="below" onClick={() => save({ fps: null, method: "early" }, true)}>
          Reset default profile
        </ButtonItem>
      </PanelSectionRow>
    </PanelSection>
  );
}

// ---------------------------------------------------------------------------------------------
// "Manually activate for game": limit a game before it starts (no restart needed)
// ---------------------------------------------------------------------------------------------


// On in the list: the game carries the limiter's launch option and its limit is on.
async function limitedGames(): Promise<string[]> {
  const attached = await attachedGames(false);
  const out: string[] = [];
  for (const appid of Object.keys(attached)) {
    if ((await getGame(appid, attached[appid] || appName(appid))).enabled) out.push(appid);
  }
  return out;
}

// The screen's highest refresh rate (what Steam reports for the built-in screen, else its last
// report or the Deck's; the backend's default while none is known).
async function highestFps(): Promise<number> {
  const info = await getInfo();
  const rates = screenRates(info.refresh_rates, !!info.display?.external);
  return rates.length > 0 ? rates[rates.length - 1] : info.default_fps;
}

// On: the limit is on and the game gets the launch option now. A game without its own profile takes
// the default profile when it starts. Off: the limit is off and the launch option is taken out; its
// own profile is kept.
async function setGameFromList(g: ListedGame, on: boolean): Promise<string | null> {
  const cur = await getGame(g.appid, g.name);
  if (on) {
    const check = await gameCheck(g.appid);
    if (check.anti_cheat && !check.anti_cheat_allowed)
      return "uses anti-cheat. Start it and allow the Mango Limiter there first (at your own risk).";
    if (check.frame_generation_by)
      return `${check.frame_generation_by} limits this game. Change the limit there – only one per game.`;
    const other = await otherFrameGen(g.appid);
    if (other) return `${other} is on for this game. Turn it off there first – only one per game.`;
    const start = await getDefaultProfile();
    const running = currentApp()?.appid === g.appid; // turned on in the running game: its own at once
    const after = cur.profile
      ? await setGame(g.appid, g.name, true, cur.fps, cur.method, cur.own || running)
      : await setGame(g.appid, g.name, true, start.fps ?? (await highestFps()), start.method, running);
    return (await applyLaunchOptions(g.appid, g.name, after.part, true, after.gl)) ? null : "could not change the launch options.";
  }
  if (cur.own) await setGame(g.appid, g.name, false, cur.fps, cur.method, true);
  if (!(await applyLaunchOptions(g.appid, g.name, "", false))) return "could not change the launch options.";
  if (cur.profile && !cur.own) await deleteGame(g.appid); // never started: there is no profile to keep
  return null;
}

function GamesView({ onBack }: { onBack: () => void }) {
  return (
    <GamesPage
      onBack={onBack}
      plugin="Mango Limiter"
      installed={() => installedGames()}
      enabledGames={limitedGames}
      setGame={setGameFromList}
      ownProfiles={async () => (await getProfiles()).filter((p) => p.own).map((p) => p.appid)}
      deleteText={(g) => deleteTextFor(g.appid, g.name)}
      deleteProfile={(g) => deleteProfileOf(g.appid, g.name)}
      allButtons
      note="Turned on here, a game is limited from its next start (OpenGL games: one restart), with your default profile. That copy is then its own profile."
    />
  );
}

function MainContent({ openGames }: { openGames: () => void }) {
  const [info, setInfo] = useState<Info | null>(null);
  const [app, setApp] = useState<RunningApp | null>(currentApp());
  const [game, setGameState] = useState<Game | null>(null);
  const [live, setLive] = useState<Live | null>(null);
  const [stale, setStale] = useState<{ plugin: string; name: string }[]>([]);
  // The toggle is never drawn anew: a replaced control loses the focus, and Steam then gives the
  // press to another one. It shows the wanted state while it is checked; a refused change sets it
  // back, and that change of its state is what Steam's toggle follows.
  const [wanted, setWanted] = useState<boolean | null>(null);
  const [auto, setAuto] = useState(true);
  const [, setTick] = useState(0);
  useEffect(() => {
    const f = () => setTick((n) => n + 1);
    settingUpListeners.add(f);
    return () => {
      settingUpListeners.delete(f);
    };
  }, []);
  const steamNote = useSteamNote();
  const saveTimer = useRef<number | null>(null);

  useEffect(() => {
    getInfo().then(setInfo);
    getSteamAuto().then(setAuto).catch(() => {});
    const t = window.setInterval(
      () =>
        setApp((prev) => followApp(prev, currentApp())),
      1000,
    );
    return () => window.clearInterval(t);
  }, []);

  // "Delete game profile" stays where it is after its press (a button that goes away loses the focus)
  const [hadProfile, setHadProfile] = useState(false);
  useEffect(() => {
    if (game?.own) setHadProfile(true);
  }, [game?.own]);

  useEffect(() => {
    setHadProfile(false);
    setGameState(null);
    setLive(null);
    setStale([]);
    if (!app) return;
    getGame(app.appid, app.name).then(setGameState);
    staleWrappers(app.appid).then(setStale).catch(() => {});
  }, [app?.appid]);

  useEffect(() => {
    if (!app) return;
    let stop = false;
    const poll = async () => {
      const l = await getLive(app.appid);
      if (stop) return;
      setLive(l);
      // An OpenGL game: the Vulkan layer never joins it; it gets MangoHud's command instead (from
      // its next start). switchToOpenGL does that (also with the panel closed); the panel shows it.
      if (l.running && l.with_option && !l.loaded && l.opengl) {
        await switchToOpenGL(app.appid, app.name);
        if (!stop) setGameState(await getGame(app.appid, app.name));
      }
    };
    poll();
    const t = window.setInterval(poll, 2000);
    return () => {
      stop = true;
      window.clearInterval(t);
    };
  }, [app?.appid]);

  if (!info)
    return (
      <PanelSection>
        <PanelSectionRow>
          <Note>Loading…</Note>
        </PanelSectionRow>
      </PanelSection>
    );

  const rates = screenRates(info.refresh_rates, !!info.display?.external);
  // the slider's top: the screen's highest refresh rate (the backend's default while none is known)
  const maxFps = rates.length > 0 ? rates[rates.length - 1] : info.default_fps;
  // Like Steam's own slider: only frame rates that fit a refresh rate of the built-in screen (without
  // VRR, e.g. the Deck). On the LCD Deck that leaves out 31-39 FPS. Not with an external display or
  // with VRR on in Steam (the screen then follows the frame rate).
  const allowed = Array.from({ length: maxFps - 19 }, (_, i) => 20 + i).filter((f) => fittingRefresh(f, rates) > 0);
  const snapFps = (v: number, prev: number): number => {
    if (live?.external || steamNote.vrr || allowed.length === 0 || allowed.includes(v)) return v;
    const up = allowed.find((f) => f > v);
    const down = [...allowed].reverse().find((f) => f < v);
    if (up === undefined) return down ?? v;
    if (down === undefined) return up;
    return v > prev ? up : down; // jump over the gap in the direction the slider moves
  };

  // The controls edit the running game's settings. Changes apply at once (MangoHud re-reads its file).
  const save = (s: Settings, now = false) => {
    if (!app || !game) return;
    if (saveTimer.current) window.clearTimeout(saveTimer.current);
    setGameState({ ...game, ...s });
    const doSave = async () => {
      setGameState(await setGame(app.appid, app.name, s.enabled, s.fps, s.method, true));
      // turning the limit on while a game runs: the game gets the launch option now
      if (s.enabled) {
        const g = await ensureAttached(app.appid, app.name);
        if (g) setGameState(g);
      } else {
        // off: the launch option leaves at once (as in Decky LS and Smooth Frames). The running game
        // keeps MangoHud until it ends, so turning the limit on again works without a restart.
        await applyLaunchOptions(app.appid, app.name, "", false);
        setGameState(await getGame(app.appid, app.name));
      }
      syncSteam().catch(() => {});
    };
    if (now) doSave();
    else saveTimer.current = window.setTimeout(doSave, 300);
  };

  // Decky Smooth Frames or Decky LS limits the running game: said first, so the settings below
  // (which then only apply to other games) are not taken for this game's limit
  const other = app && live?.frame_generation_by ? live.other : null;
  const controlsSection = (
    <PanelSection>
      {app && game && (
        <PanelSectionRow>
          <ToggleField
            label="Limit frame rate"
            description={app.name}
            checked={wanted ?? game.enabled}
            // a game turned on for the first time takes the default profile (see DefaultSettings)
            onChange={async (on: boolean) => {
              setWanted(on);
              const other = on ? await otherFrameGen(app.appid) : null;
              const start = await getDefaultProfile();
              setWanted(null); // from here on the game's state (refused: the toggle goes back)
              if (other) {
                toaster.toast({ title: "Decky Mango Limiter", body: `${other} is on for this game. Turn it off there first – only one per game.` });
                return;
              }
              save(game.profile ? { ...game, enabled: on } : { enabled: on, fps: start.fps ?? maxFps, method: start.method }, true);
            }}
          />
        </PanelSectionRow>
      )}
      {app && game && game.enabled && (
        <>
          <PanelSectionRow>
            <SliderField
              label="Frame rate"
              value={game.fps}
              min={20}
              max={maxFps}
              step={1}
              showValue
              onChange={(v: number) => save({ ...game, fps: snapFps(v, game.fps) })}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <DropdownItem
              label="Method"
              rgOptions={METHOD_OPTIONS}
              selectedOption={game.method}
              onChange={(o: { data: Method }) => save({ ...game, method: o.data }, true)}
            />
          </PanelSectionRow>
        </>
      )}
      <PanelSectionRow>
        <ToggleField
          label="Set Steam's refresh rate"
          description={
            steamNote.vrr
              ? "Greyed out because VRR is on: the screen follows the frame rate by itself, so there is no refresh rate to fit. Steam's frame limit still stays off."
              : "Built-in screen, while a game is limited: sets the refresh rate that fits the frame rate. Turned off, you set it yourself; Steam's frame limit stays off either way."
          }
          disabled={steamNote.vrr}
          checked={auto}
          onChange={async (on: boolean) => {
            setAuto(await setSteamAuto(on));
            syncSteam().catch(() => {});
          }}
        />
      </PanelSectionRow>
    </PanelSection>
  );

  // Decky Smooth Frames or Decky LS limits the running game: only its limit is shown here, no
  // controls (the Mango Limiter's frame rate does not apply to this game; it is set outside it)
  const settingsSection =
    app && live?.frame_generation_by ? (
      <PanelSection>
        <PanelSectionRow>
          <Warning tone="yellow" title={other && other.limit > 0 ? `Limited by ${other.name}: ${other.limit} FPS` : `Limited by ${live.frame_generation_by}`}>
            {other && other.limit > 0 && other.frame_generation && other.output > other.limit
              ? `${other.output} FPS on screen with frame generation. `
              : other && other.limit > 0 && !other.frame_generation
                ? "Real frames only (Compare). "
                : ""}
            {live.frame_generation_by} limits this game and sets Steam's refresh rate, so the Mango Limiter steps back here.
            Change the limit in {live.frame_generation_by}. The Mango Limiter's own settings are shown outside this game.
          </Warning>
        </PanelSectionRow>
      </PanelSection>
    ) : (
      controlsSection
    );

  const noMango = !info.layer && (
    <PanelSectionRow>
      <Warning tone="red" title="MangoHud is not installed">
        This plugin limits with MangoHud's Vulkan layer, and none was found on this system. Without it, games run without a
        limit.
      </Warning>
    </PanelSectionRow>
  );

  if (!app || !game)
    return (
      <>
        {settingsSection}
        <PanelSection>
          {noMango}
          <PanelSectionRow>
            <Note>
              Start a game to limit it: the limit applies from that game&apos;s next start, after that changes apply at once.
              To skip that restart, turn games on before they start with Manually activate for game.
            </Note>
          </PanelSectionRow>
        </PanelSection>
        {!app && <DefaultProfile maxFps={maxFps} snap={snapFps} />}
        <OpenGamesButton onOpen={openGames} description="Limit a game before it starts, or delete its profile." />
        <MangoFlatpakSection />
        <AntiCheatReset />
        <DeleteEverywhere />
      </>
    );

  const acBlocked = !!live?.anti_cheat && !live.anti_cheat_ok;
  const limiting = !!live && live.limit > 0;
  // What the user has to do (restart, keep the game open) or must know: shown at the top.
  const action =
    !game.enabled || acBlocked || live?.frame_generation_by ? null : settingUp.has(app.appid) ? (
      <Warning tone="yellow" title={`Keep ${app.name} open a moment`}>
        The limiter is being set up for this game (it checks how the game draws). Then restart the game once.
      </Warning>
    ) : !game.attached ? (
      <Note color={TONE.yellow}>Setting up… (the limiter is added to this game&apos;s launch options)</Note>
    ) : live?.running && !live.loaded && !live.with_option ? (
      <Warning tone="yellow" title={`Restart ${app.name} once`}>
        MangoHud loads when the game starts. From then on, changes apply at once.
      </Warning>
    ) : live?.running && !live.loaded && live.opengl && !game.gl && live.mangohud_command ? (
      <Note color={TONE.yellow}>Checking how {app.name} draws…</Note>
    ) : live?.running && !live.loaded && live.opengl && !game.gl ? (
      <Warning tone="yellow" title="This OpenGL game can't be limited">
        It draws with OpenGL, and MangoHud&apos;s &quot;mangohud&quot; command, which OpenGL games need, is not installed.
      </Warning>
    ) : live?.running && !live.loaded && game.gl && !live.with_gl ? (
      <Warning tone="yellow" title={`Restart ${app.name} once more`}>
        It draws with OpenGL and now starts through MangoHud&apos;s command.
      </Warning>
    ) : live?.running && !live.loaded && live.with_gl ? (
      <Warning tone="yellow" title="MangoHud could not join this game">
        It started through MangoHud&apos;s command, but MangoHud is not in it (for example a 32-bit game without
        MangoHud&apos;s 32-bit libraries), so it runs without a limit.
      </Warning>
    ) : null;


  return (
    <>
      {action && (
        <PanelSection>
          <PanelSectionRow>{action}</PanelSectionRow>
        </PanelSection>
      )}
      {settingsSection}

      <PanelSection title={app.name}>
        {noMango}
        {live?.anti_cheat && (
          <>
            <PanelSectionRow>
              {live.anti_cheat_ok ? (
                <Note color={TONE.yellow}>This game uses anti-cheat. You allowed the limiter in it, at your own risk.</Note>
              ) : (
                <Warning tone="red" title="This game uses anti-cheat">
                  The Mango Limiter ignores it. MangoHud runs inside the game, and an anti-cheat could take that for a cheat
                  and ban the account, above all in online games.
                </Warning>
              )}
            </PanelSectionRow>
            <PanelSectionRow>
              <ButtonItem
                layout="below"
                onClick={async () => {
                  const ok = await setAntiCheatAllowed(app.appid, !live.anti_cheat_ok);
                  setLive({ ...live, anti_cheat_ok: ok });
                  if (ok) {
                    const g = await ensureAttached(app.appid, app.name);
                    if (g) setGameState(g);
                  }
                }}
              >
                {live.anti_cheat_ok ? "Ignore this game again" : "Limit anyway (at your own risk)"}
              </ButtonItem>
            </PanelSectionRow>
          </>
        )}
        {stale.map((w) => (
          <PanelSectionRow key={w.plugin}>
            <Warning tone="yellow" title={`${w.name} is still in the launch options`}>
              {w.name} does not run, but this game still starts through it, which can keep MangoHud out.
            </Warning>
            <ButtonItem
              layout="below"
              onClick={async () => {
                await removeWrapper(app.appid, w.plugin);
                setStale(await staleWrappers(app.appid));
                toaster.toast({ title: "Decky Mango Limiter", body: `${w.name} removed: restart ${app.name}.` });
              }}
            >
              Remove {w.name} from this game
            </ButtonItem>
          </PanelSectionRow>
        ))}
        {game.enabled && !acBlocked && !live?.frame_generation_by && limiting && live?.loaded && (
          <PanelSectionRow>
            <Note color={TONE.green}>
              Limited by MangoHud: {live.limit} FPS, {game.method === "early" ? "Early (smoothest)" : "Late (lowest latency)"}.
            </Note>
          </PanelSectionRow>
        )}
        {limiting && (
          <PanelSectionRow>
            <SteamPart fps={live!.limit} rates={rates} auto={auto} external={!!live?.external} note={live?.loaded ? steamNote.note : ""} problem={live?.loaded ? steamNote.problem : ""} vrr={steamNote.vrr} />
          </PanelSectionRow>
        )}
      </PanelSection>
      {(game.own || hadProfile) && (
        <PanelSection>
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              description={game.own && !game.enabled ? "Off. This game's profile is kept." : undefined}
              onClick={async () => {
                if (!game.own) return;
                askDelete("Delete game profile?", await deleteTextFor(app.appid, app.name), async () => {
                  // a change of the slider still on its way must not bring the profile back
                  if (saveTimer.current) window.clearTimeout(saveTimer.current);
                  const why = await deleteProfileOf(app.appid, app.name).catch((e) => String(e));
                  if (why) toaster.toast({ title: "Decky Mango Limiter", body: why });
                  setGameState(await getGame(app.appid, app.name));
                });
              }}
            >
              {game.own ? "Delete game profile" : "Profile deleted"}
            </ButtonItem>
          </PanelSectionRow>
        </PanelSection>
      )}

      <OpenGamesButton onOpen={openGames} description="Limit a game before it starts, or delete its profile." />
      <MangoFlatpakSection />
      <AntiCheatReset />
      <DeleteEverywhere onDone={async () => setGameState(await getGame(app.appid, app.name))} />
    </>
  );
}

// The plugin's panel: its settings, or the list of "Manually activate for game" in the same panel.
function Content() {
  const [games, setGames] = useState(false);
  return games ? <GamesView onBack={() => setGames(false)} /> : <MainContent openGames={() => setGames(true)} />;
}

export default definePlugin(() => {
  getInfo()
    .then((i) => startSteamSync(i.display?.builtin_rates ?? []))
    .catch(() => startSteamSync([]));
  // A game that starts with the limit on gets the launch option (it applies from its next start).
  const reg = (window as any).SteamClient?.GameSessions?.RegisterForAppLifetimeNotifications?.(
    async (n: { unAppID: number; bRunning: boolean }) => {
      if (!n?.bRunning || !n.unAppID) return;
      const appid = String(n.unAppID);
      const name = appName(appid);
      try {
        const before = await getGame(appid, name);
        const after = await ensureAttached(appid, name);
        if (!before.attached && after?.attached)
          toaster.toast({ title: "Decky Mango Limiter", body: `Set up for ${name}: limited from its next start.` });
        else if (after?.enabled && after.attached && !after.gl) switchToOpenGL(appid, name);
      } catch {
        /* the game runs without the limiter */
      }
    },
  );
  return {
    name: "Decky Mango Limiter",
    titleView: <div className={staticClasses.Title}>Mango Limiter</div>,
    content: <Content />,
    icon: <MdSpeed />,
    onDismount() {
      reg?.unregister?.();
      stopSteamSync();
    },
  };
});
