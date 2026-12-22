"""
Decky Mango Limiter backend.

Limits a game's frame rate with MangoHud's own limiter: fps_limit with fps_limit_method "early"
(waits before a frame is shown: the flattest frame times, like RTSS' front edge sync) or "late"
(waits after it: the lowest latency). MangoHud (https://github.com/flightlessmango/MangoHud, MIT)
is not bundled: the plugin uses the MangoHud Vulkan layer that is installed on the system.

How a game gets the limiter:
  launch option (set by the frontend):  MANGOHUD=1 MANGOHUD_CONFIGFILE=<file> %command%
  <file> = ~/.config/decky-mango-limiter/<appid>.conf, written by this backend:
      no_display              (Steam's own performance overlay stays as it is)
      fps_limit=<fps or 0>
      fps_limit_method=early|late
MangoHud watches that file and reads it again when it changes, so changes apply while the game
runs. Only the first start after the launch option was added needs the game to start again.

The files say fps_limit=0 (no limit) whenever the plugin is not running, in games with anti-cheat
the user has not allowed, and where Decky Smooth Frames or Decky LS generate frames (they limit
the real frames themselves). Settings: DECKY_PLUGIN_SETTINGS_DIR/settings.json.
"""

import asyncio
import copy
import json
import os
import re
import shutil
import subprocess
import time

import decky

# --- lumen-tools shared status (begin) ---
# The Decky plugins by lumen-tools (Decky Mango Limiter, Decky Smooth Frames,
# Decky LS, Decky Glass) tell each other what they do in which game, so that nothing runs twice.
# Every plugin writes ~/.local/share/lumen-tools/deck/<plugin>.json and reads the files of the others:
#   {"plugin": "ls-deck", "name": "Decky LS", "time": <seconds since 1970>,
#    "games": {"<appid>": {"frame_generation": true, "limit": 30, "output": 60, "scaling": false}}, ...}
# "limit": the plugin holds this game's real frames at that rate (0: it does not limit them);
# "output": frames per second on screen. A file older than SHARED_MAX_AGE seconds belongs to a
# plugin that is not running and is ignored. This block is the same in every plugin.
import json as _json

SHARED_DIR = os.path.join(decky.DECKY_USER_HOME, ".local", "share", "lumen-tools", "deck")
SHARED_MAX_AGE = 30  # seconds; every plugin rewrites its file at least every 10 seconds


def shared_write(plugin, name, games, **extra):
    data = {"plugin": plugin, "name": name, "time": int(time.time()), "games": games, **extra}
    path = os.path.join(SHARED_DIR, plugin + ".json")
    os.makedirs(SHARED_DIR, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        _json.dump(data, fh)
    _shared_own(os.path.dirname(SHARED_DIR), SHARED_DIR, tmp)
    os.replace(tmp, path)


def _shared_own(*paths):
    """Decky may run the backend as root: the shared files belong to the user."""
    if os.geteuid() != 0:
        return
    st = os.stat(decky.DECKY_USER_HOME)
    for p in paths:
        try:
            os.chown(p, st.st_uid, st.st_gid)
        except OSError:
            pass


def shared_read(own):
    """The files of the other plugins that are running now."""
    out = []
    try:
        names = os.listdir(SHARED_DIR)
    except OSError:
        return out
    for f in names:
        if not f.endswith(".json") or f == own + ".json":
            continue
        try:
            with open(os.path.join(SHARED_DIR, f), encoding="utf-8") as fh:
                data = _json.load(fh)
            if time.time() - float(data.get("time", 0)) < SHARED_MAX_AGE and isinstance(data.get("games"), dict):
                out.append(data)
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    return out


def shared_game(own, appid):
    """What the other running plugins do in this game: [{"plugin", "name", "frame_generation", "limit", ...}]."""
    out = []
    for data in shared_read(own):
        g = data["games"].get(str(appid))
        if isinstance(g, dict):
            out.append({"plugin": data.get("plugin", ""), "name": data.get("name", ""), **g})
    return out


def shared_remove(plugin):
    try:
        os.remove(os.path.join(SHARED_DIR, plugin + ".json"))
    except OSError:
        pass

# Anti-cheat: a game whose folder holds EasyAntiCheat, BattlEye or similar files is left untouched
# by the plugins until the user allows it for that game, at their own risk (Vulkan layers like these
# are common on Linux, but no anti-cheat promises to allow them). The allowance is shared by all
# plugins: ~/.local/share/lumen-tools/deck/anti-cheat-ok/<appid>.
ANTI_CHEAT_MARKERS = ("easyanticheat", "battleye", "beservice.exe", "beservice_x64.exe", "start_protected_game.exe",
                      "eaanticheat.gameservicelauncher.exe", "anticheat", "nprotect", "xigncode", "gameguard", "vgk.sys",
                      "mhypbase.dll")
_STEAM_ROOTS = (os.path.join(decky.DECKY_USER_HOME, ".local", "share", "Steam"),
                os.path.join(decky.DECKY_USER_HOME, ".steam", "steam"))
_anti_cheat_cache = {}


def steam_install_dir(appid):
    """The folder a Steam game is installed in (from the Steam libraries' appmanifest files), or None."""
    libraries = []
    for root in _STEAM_ROOTS:
        try:
            with open(os.path.join(root, "steamapps", "libraryfolders.vdf"), encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    parts = line.strip().split('"')
                    if len(parts) >= 4 and parts[1].lower() == "path":
                        libraries.append(parts[3].replace("\\\\", "\\"))
        except OSError:
            pass
        libraries.append(root)
    seen = set()
    for lib in libraries:
        real = os.path.realpath(lib)
        if real in seen:
            continue
        seen.add(real)
        try:
            with open(os.path.join(lib, "steamapps", f"appmanifest_{int(appid)}.acf"), encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    parts = line.strip().split('"')
                    if len(parts) >= 4 and parts[1].lower() == "installdir":
                        path = os.path.join(lib, "steamapps", "common", parts[3])
                        return path if os.path.isdir(path) else None
        except (OSError, ValueError):
            pass
    return None


# A game's own frame generation, shipped as DLLs next to the game: under Proton it shows real and
# generated frames itself, so a limiter outside the game (e.g. Steam's) holds the frames on
# screen, not the real ones. The plugins then point to the game's own frame limit.
FRAME_GENERATION_FILES = {
    "amd_fidelityfx_dx12.dll": "fsr", "amd_fidelityfx_loader_dx12.dll": "fsr",
    "amd_fidelityfx_framegeneration_dx12.dll": "fsr", "ffx_frameinterpolation_x64.dll": "fsr",
    "ffx_fsr3_x64.dll": "fsr", "amd_fidelityfx_vk.dll": "fsr", "libxess_fg.dll": "xess",
}


def _scan_game(appid):
    """Anti-cheat and frame generation files in the game's folder (up to 3 levels deep), once a minute."""
    appid = str(appid)
    hit = _anti_cheat_cache.get(appid)
    if hit and time.time() - hit[1] < 60:
        return hit[0]
    found = {"anti_cheat": False, "frame_generation": ""}
    top = steam_install_dir(appid)
    if top:
        base = top.rstrip(os.sep).count(os.sep)
        for root, dirs, files in os.walk(top):
            if root.count(os.sep) - base >= 3:
                dirs[:] = []
            for n in dirs + files:
                low = n.lower()
                if low in ANTI_CHEAT_MARKERS:
                    found["anti_cheat"] = True
                if low in FRAME_GENERATION_FILES and not found["frame_generation"]:
                    found["frame_generation"] = FRAME_GENERATION_FILES[low]
    _anti_cheat_cache[appid] = (found, time.time())
    return found


def has_anti_cheat(appid):
    """True if the game's folder (up to 3 levels deep) holds files of a known anti-cheat."""
    return _scan_game(appid)["anti_cheat"]


ANTI_CHEAT_OK_DIR = os.path.join(SHARED_DIR, "anti-cheat-ok")


def anti_cheat_allowed(appid):
    """The user allowed the plugins in this anti-cheat game (in any of them)."""
    return os.path.exists(os.path.join(ANTI_CHEAT_OK_DIR, str(int(appid))))


def anti_cheat_blocked(appid):
    """The game uses anti-cheat and the user has not allowed the plugins in it: they leave it untouched."""
    return has_anti_cheat(appid) and not anti_cheat_allowed(appid)


def set_anti_cheat_allowed(appid, allowed):
    path = os.path.join(ANTI_CHEAT_OK_DIR, str(int(appid)))
    if allowed:
        os.makedirs(ANTI_CHEAT_OK_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("Allowed although the game uses anti-cheat, at the user's own risk.\n")
        _shared_own(os.path.dirname(SHARED_DIR), SHARED_DIR, ANTI_CHEAT_OK_DIR, path)
    else:
        try:
            os.remove(path)
        except OSError:
            pass


def anti_cheat_allowed_games():
    """The app ids of all anti-cheat games the user allowed."""
    try:
        return sorted(n for n in os.listdir(ANTI_CHEAT_OK_DIR) if n.isdigit())
    except OSError:
        return []


def reset_anti_cheat():
    """All anti-cheat games are left untouched again. Returns how many were allowed."""
    games = anti_cheat_allowed_games()
    for appid in games:
        set_anti_cheat_allowed(appid, False)
    return len(games)


def game_frame_generation(appid):
    """"fsr" or "xess" if the game ships its own frame generation as DLLs, else ""."""
    return _scan_game(appid)["frame_generation"]

# Steam's launch options of every game, from localconfig.vdf of every Steam account on the Deck:
# lets a plugin find the games that still carry its launch option, whatever its own settings say
# (Steam writes the file with some delay; shortcuts are not in it).
def _lt_vdf_tokens(text):
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "{}":
            yield c == "{"  # True: open, False: close
            i += 1
        elif c == '"':
            j, out = i + 1, []
            while j < n and text[j] != '"':
                if text[j] == "\\" and j + 1 < n:
                    j += 1
                out.append(text[j])
                j += 1
            yield "".join(out)
            i = j + 1
        elif c == "/" and text.startswith("//", i):
            i = text.find("\n", i)
            i = n if i < 0 else i
        else:
            i += 1


def steam_launch_options():
    """{appid: launch options} of every Steam game that has some."""
    found, seen = {}, set()
    for root in _STEAM_ROOTS:
        userdata = os.path.join(root, "userdata")
        try:
            users = os.listdir(userdata)
        except OSError:
            continue
        for user in users:
            path = os.path.join(userdata, user, "config", "localconfig.vdf")
            real = os.path.realpath(path)
            if real in seen or not os.path.isfile(path):
                continue
            seen.add(real)
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    tokens = list(_lt_vdf_tokens(fh.read()))
            except OSError:
                continue
            stack, i = [], 0
            while i < len(tokens):
                t = tokens[i]
                nxt = tokens[i + 1] if i + 1 < len(tokens) else None
                if t is False:
                    if stack:
                        stack.pop()
                    i += 1
                elif isinstance(t, str) and nxt is True:
                    stack.append(t)
                    i += 2
                elif isinstance(t, str) and isinstance(nxt, str):
                    if t.lower() == "launchoptions" and nxt and stack and stack[-1].isdigit():
                        found[stack[-1]] = nxt
                    i += 2
                else:
                    i += 1
    return found


def games_with_launch_option_part(marker):
    """App ids whose launch options contain marker (e.g. a plugin's wrapper name)."""
    return sorted((a for a, o in steam_launch_options().items() if marker in o), key=int)


def plugin_running(plugin):
    """Whether another lumen-tools plugin wrote its shared status in the last 30 s."""
    return any(d.get("plugin") == plugin for d in shared_read(""))

# --- lumen-tools shared status (end) ---


# --- lumen-tools installed games (begin) ---
# The installed Steam games for "Manually activate for game" (same block in all lumen-tools Decky
# plugins). The approach is adapted from Decky LSFG-VK by Kurt Himebauch (BSD-3-Clause,
# https://github.com/xXJSONDeruloXx/decky-lsfg-vk): the games come from the appmanifest files of
# every Steam library, and Proton, the Steam Linux Runtimes and other tools are left out. Non-Steam
# games are added by the frontend (Steam's shortcuts).
NOT_GAMES = {
    "858280", "961940", "1054830", "1113280", "1245040", "1420170", "1493710", "1580130", "1887720",
    "2180100", "2348590", "2805730", "3658110", "4628710", "4628740", "4427310",  # Proton
    "1070560", "1391110", "1628350", "4183110", "4185400", "4690330",  # Steam Linux Runtime
    "228980",  # Steamworks Common Redistributables
    "3029110", "3127680",  # Lepton, FEX
    "993090",  # Lossless Scaling (a tool here, not a game)
}


def steam_libraries():
    """Every Steam library folder (Steam's own and the ones in libraryfolders.vdf), each once."""
    found = []
    for root in _STEAM_ROOTS:
        found.append(root)
        for vdf in (os.path.join(root, "steamapps", "libraryfolders.vdf"),
                    os.path.join(root, "config", "libraryfolders.vdf")):
            try:
                with open(vdf, encoding="utf-8", errors="replace") as fh:
                    for m in re.finditer(r'(?m)^\s*"path"\s+"((?:\\.|[^"])*)"', fh.read()):
                        found.append(m.group(1).replace('\\"', '"').replace("\\\\", "\\"))
            except OSError:
                pass
    seen, out = set(), []
    for path in found:
        real = os.path.realpath(path)
        if real not in seen and os.path.isdir(os.path.join(path, "steamapps")):
            seen.add(real)
            out.append(path)
    return out


def installed_games():
    """The installed Steam games: [{"appid", "name"}], tools left out."""
    games = {}
    for lib in steam_libraries():
        folder = os.path.join(lib, "steamapps")
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for n in names:
            m = re.fullmatch(r"appmanifest_(\d+)\.acf", n)
            if not m or m.group(1) in NOT_GAMES or m.group(1) in games:
                continue
            name = ""
            try:
                with open(os.path.join(folder, n), encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        parts = line.strip().split('"')
                        if len(parts) >= 4 and parts[1].lower() == "name":
                            name = parts[3]
                            break
            except OSError:
                continue
            games[m.group(1)] = {"appid": m.group(1), "name": name or f"App {m.group(1)}"}
    return sorted(games.values(), key=lambda g: g["name"].lower())
# --- lumen-tools installed games (end) ---

# --- lumen-tools mangohud flatpak (begin) ---
# MangoHud for Flatpak apps (e.g. RetroDECK, Heroic). The system's Vulkan layers do not reach into a
# Flatpak: there MangoHud comes from Flathub's extension org.freedesktop.Platform.VulkanLayer.MangoHud,
# one per runtime version (24.08, 25.08 ...), and Flatpak does not install it with the apps. Kept up
# to date automatically when the plugin starts ("Check now" in the panel runs it at once): for every runtime
# version the installed Flatpaks use (the versions of their graphics drivers,
# org.freedesktop.Platform.GL.default, "-extra" variants included) MangoHud is installed or updated;
# MangoHud versions no Flatpak uses any more are removed. Without any Flatpak app needing it, the newest
# version on Flathub is kept installed and all others are removed. Everything happens in the user's own
# Flatpak installation (~/.local/share/flatpak, "--user"): the plugin may change that without a password,
# a system-wide installation needs one (in Game Mode nobody can give it: "Deploy not allowed for user").
# Flatpak apps installed system-wide (RetroDECK ...) load extensions from the user's installation too.
# MangoHud versions installed system-wide are left as they are. Nothing else is touched.
# Same block in all lumen-tools Decky plugins (Mango Limiter, Decky LS, Smooth Frames).
import fcntl as _fp_fcntl

FLATPAK_MANGOHUD = "org.freedesktop.Platform.VulkanLayer.MangoHud"
FLATPAK_STATE_FILE = os.path.join(SHARED_DIR, "mangohud-flatpak.json")
FLATPAK_LOCK_FILE = os.path.join(SHARED_DIR, "mangohud-flatpak.lock")
FLATPAK_RECENT = 30 * 60  # seconds: another plugin's automatic check this recent is not repeated
FLATPAK_FLATHUB = "https://dl.flathub.org/repo/flathub.flatpakrepo"  # added to the user's installation if missing


def _flatpak_exe():
    return shutil.which("flatpak") or ("/usr/bin/flatpak" if os.path.exists("/usr/bin/flatpak") else None)


def _flatpak(*args, timeout=900):
    """(exit code, output) of a flatpak command. Decky's own libraries are kept out of it. Always as the
    user (also when Decky runs the backend as root), so "--user" means the user's own installation."""
    env = dict(os.environ, LC_ALL="C", LANG="C", LD_LIBRARY_PATH="")
    as_user = {}
    if os.geteuid() == 0:
        st = os.stat(decky.DECKY_USER_HOME)
        as_user = {"user": st.st_uid, "group": st.st_gid}
        env["HOME"] = decky.DECKY_USER_HOME
        env.pop("XDG_DATA_HOME", None)
    try:
        r = subprocess.run([_flatpak_exe(), *args], capture_output=True, text=True, timeout=timeout, env=env,
                           **as_user)
        return r.returncode, (r.stdout + "\n" + r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as err:
        return -1, str(err)


def flatpak_mangohud_load():
    try:
        with open(FLATPAK_STATE_FILE, encoding="utf-8") as fh:
            data = _json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _flatpak_mangohud_save(data):
    os.makedirs(SHARED_DIR, exist_ok=True)
    tmp = FLATPAK_STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        _json.dump(data, fh)
    _shared_own(os.path.dirname(SHARED_DIR), SHARED_DIR, tmp)
    os.replace(tmp, FLATPAK_STATE_FILE)


def flatpak_mangohud_state():
    """{"time", "state", "text"}: the last result."""
    data = flatpak_mangohud_load()
    return {"time": int(data.get("time") or 0), "state": str(data.get("state") or ""), "text": str(data.get("text") or "")}


def _offline(out):
    low = out.lower()
    return any(w in low for w in ("resolve", "connect", "network", "timed out", "timeout", "unable to load summary",
                                  "could not load summary", "temporary failure"))


def _flatpak_commit(ref):
    rc, out = _flatpak("info", "--user", "--show-commit", ref, timeout=60)
    return out.strip() if rc == 0 else ""


def _flatpak_user_flathub():
    """Makes sure the user's installation knows Flathub. None when it does, else the error output."""
    rc, out = _flatpak("remotes", "--user", "--columns=name", timeout=60)
    if rc == 0 and "flathub" in out.split():
        return None
    rc, out = _flatpak("remote-add", "--user", "--if-not-exists", "flathub", FLATPAK_FLATHUB, timeout=300)
    return None if rc == 0 else (out or str(rc))


def _flatpak_mangohud_run():
    """Installs, updates and removes MangoHud for Flatpak apps. {"state", "text"} for the panel."""
    if not _flatpak_exe():
        return {"state": "ok", "text": "Flatpak is not installed on this device: nothing to do."}
    rc, out = _flatpak("list", "--runtime", "--columns=application,branch,installation", timeout=120)
    if rc != 0:
        return {"state": "error", "text": f"Flatpak could not list what is installed: {out.splitlines()[-1] if out else rc}"}
    need, have = set(), set()  # have: MangoHud versions in the user's installation (the only ones changed)
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        if parts[0] == "org.freedesktop.Platform.GL.default":
            need.add(re.sub(r"-?extra$", "", parts[1]))  # apps of either installation
        elif parts[0] == FLATPAK_MANGOHUD and len(parts) >= 3 and parts[2] == "user":
            have.add(parts[1])
    need.discard("")
    err = _flatpak_user_flathub()
    if err:
        return {"state": "offline" if _offline(err) else "error",
                "text": "Flathub could not be set up for the user: nothing changed. "
                        + ("Try again later." if _offline(err) else err.splitlines()[-1])}
    newest_only = False
    if not need:
        # No Flatpak app needs MangoHud right now: the newest version on Flathub is kept installed
        # (ready for a Flatpak app installed later, also after this plugin is removed), all others go.
        rc, out = _flatpak("remote-ls", "--user", "flathub", "--runtime", "--columns=application,branch", timeout=300)
        if rc != 0:
            return {"state": "offline" if _offline(out) else "error",
                    "text": "Flathub could not be reached: nothing changed. Try again later."}
        branches = [p[1] for p in (line.split() for line in out.splitlines()) if len(p) >= 2 and p[0] == FLATPAK_MANGOHUD]
        if not branches:
            return {"state": "error", "text": "Flathub lists no MangoHud for Flatpak apps: nothing changed."}
        need = {max(branches, key=lambda b: [int(x) if x.isdigit() else 0 for x in re.split(r"[.-]", b)])}
        newest_only = True
    installed, updated, current, none, removed, failed = [], [], [], [], [], []
    offline = False
    for v in sorted(need):
        ref = f"{FLATPAK_MANGOHUD}//{v}"
        rc, out = _flatpak("remote-info", "--user", "flathub", ref, timeout=120)
        if rc != 0:
            if _offline(out):
                offline = True
            else:
                none.append(v)  # Flathub has no MangoHud for this runtime version
            continue
        before = _flatpak_commit(ref) if v in have else ""
        rc, out = _flatpak("install", "--user", "-y", "--noninteractive", "--or-update", "flathub", ref)
        if rc != 0:
            if _offline(out):
                offline = True
            else:
                failed.append(f"{v} ({out.splitlines()[-1] if out else rc})")
            continue
        if v not in have:
            installed.append(v)
        elif _flatpak_commit(ref) != before:
            updated.append(v)
        else:
            current.append(v)
    for v in sorted(have - need):
        rc, out = _flatpak("uninstall", "--user", "-y", "--noninteractive", f"{FLATPAK_MANGOHUD}//{v}")
        if rc == 0:
            removed.append(v)
        else:
            failed.append(f"removing {v} ({out.splitlines()[-1] if out else rc})")
    parts = []
    if installed:
        parts.append("Installed MangoHud " + ", ".join(installed) + ".")
    if updated:
        parts.append("Updated MangoHud " + ", ".join(updated) + ".")
    if removed:
        parts.append("Removed MangoHud " + ", ".join(removed) + " (no Flatpak app uses it any more).")
    if newest_only:
        parts.insert(0, "No Flatpak app needs MangoHud right now: the newest version is kept ready for later.")
    if current and not (installed or updated or removed):
        parts.append("All versions fit: MangoHud " + ", ".join(current) + " is installed and up to date. Nothing had to be done.")
    elif current:
        parts.append("Already up to date: " + ", ".join(current) + ".")
    if none:
        parts.append("Flathub has no MangoHud for " + ", ".join(none) + " (skipped).")
    if offline:
        parts.append("Flathub could not be reached: try again later.")
    if failed:
        parts.append("Could not change: " + "; ".join(failed) + ".")
    state = "error" if failed else "offline" if offline else "changed" if (installed or updated or removed) else "ok"
    return {"state": state, "text": " ".join(parts) or "Nothing had to be done."}


def flatpak_mangohud_check(force=False):
    """Runs the check once at a time across all lumen-tools plugins. Automatic (not forced): skipped
    when another plugin checked within FLATPAK_RECENT (the last result is returned)."""
    os.makedirs(SHARED_DIR, exist_ok=True)
    with open(FLATPAK_LOCK_FILE, "a", encoding="utf-8") as lock:
        _shared_own(FLATPAK_LOCK_FILE)
        _fp_fcntl.flock(lock, _fp_fcntl.LOCK_EX)
        try:
            data = flatpak_mangohud_load()
            if not force and time.time() - float(data.get("time") or 0) < FLATPAK_RECENT:
                return flatpak_mangohud_state()
            result = _flatpak_mangohud_run()
            _flatpak_mangohud_save({"time": int(time.time()), **result})
            return flatpak_mangohud_state()
        finally:
            _fp_fcntl.flock(lock, _fp_fcntl.LOCK_UN)
# --- lumen-tools mangohud flatpak (end) ---

# ------------------------------------------------------------------------------------- settings

HOME = decky.DECKY_USER_HOME
CONF_DIR = os.path.join(HOME, ".config", "decky-mango-limiter")
SETTINGS_FILE = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "settings.json")
METHODS = ("early", "late")
PLUGIN_ID = "mango-limiter"
PLUGIN_NAME = "Decky Mango Limiter"

# where a MangoHud Vulkan layer can be registered (implicit, enabled with MANGOHUD=1)
LAYER_DIRS = [
    "/usr/share/vulkan/implicit_layer.d",
    "/etc/vulkan/implicit_layer.d",
    "/usr/local/share/vulkan/implicit_layer.d",
    os.path.join(HOME, ".local/share/vulkan/implicit_layer.d"),
]


def _deck_model():
    """'lcd', 'oled' or None, from the DMI product name (Jupiter / Galileo)."""
    try:
        with open("/sys/devices/virtual/dmi/id/board_vendor", "r") as fh:
            vendor = fh.read().strip()
        with open("/sys/devices/virtual/dmi/id/product_name", "r") as fh:
            product = fh.read().strip()
    except OSError:
        return None
    if vendor != "Valve":
        return None
    return {"Jupiter": "lcd", "Galileo": "oled"}.get(product)


DECK_MODEL = _deck_model()
# The Steam Deck's own refresh range (LCD 40-60 Hz, OLED 45-90 Hz).
DECK_RATES = {"lcd": (40, 60), "oled": (45, 90)}.get(DECK_MODEL or "")

# ---------------------------------------------------------------------------------------------
# lumen-tools display (same block in Decky LS, Smooth Frames and Mango Limiter)
# The display that shows the game is checked whenever it matters (nothing is learned or stored),
# on any SteamOS device: a handheld's built-in screen, a dock, a TV or a Steam Machine.
#   built-in screen: the refresh rates from its EDID (the Deck: its known range)
#   external display: the refresh rate gamescope runs it at now (the mode the user chose; the
#                     plugins never change an external display's refresh rate), else its EDID
# Steam's own report of the built-in screen's range still wins in the frontend once it is there.
# ---------------------------------------------------------------------------------------------

DRM_DIR = "/sys/class/drm"


def _edid_rates(edid: bytes):
    """(lowest, highest) refresh rate in an EDID, or None. Highest: the fastest detailed timing or
    the range limits' top (VRR); lowest: the range limits' bottom, else the highest."""
    if len(edid) < 128 or edid[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        return None
    rates, lo, hi = [], 0, 0

    def descriptor(d):
        nonlocal lo, hi
        clock = (d[0] | d[1] << 8) * 10000
        if clock:
            h = (d[2] | (d[4] & 0xF0) << 4) + (d[3] | (d[4] & 0x0F) << 8)
            v = (d[5] | (d[7] & 0xF0) << 4) + (d[6] | (d[7] & 0x0F) << 8)
            if h and v and not d[17] & 0x80:  # interlaced modes left out
                rates.append(round(clock / (h * v)))
        elif d[3] == 0xFD:  # display range limits
            lo = d[5] + (255 if d[4] & 0x03 == 0x03 else 0)
            hi = d[6] + (255 if d[4] & 0x02 else 0)

    for off in (54, 72, 90, 108):
        descriptor(edid[off:off + 18])
    for i in range(1, min(edid[126], len(edid) // 128 - 1) + 1):
        block = edid[128 * i:128 * (i + 1)]
        if block[0] == 0x02 and block[2] >= 4:  # CTA extension: its detailed timings
            for off in range(block[2], 110, 18):
                if not (block[off] or block[off + 1]):
                    break
                descriptor(block[off:off + 18])
    top = max(rates + [hi]) if rates or hi else 0
    if not 10 <= top <= 1000:
        return None
    bottom = lo if 10 <= lo <= top else top
    return bottom, top


def _connectors():
    """(name, external) of every connected display, e.g. ("card1-eDP-1", False)."""
    out = []
    try:
        names = sorted(os.listdir(DRM_DIR))
    except OSError:
        return out
    for name in names:
        if "-" not in name or "Writeback" in name:
            continue
        try:
            with open(os.path.join(DRM_DIR, name, "status"), encoding="utf-8") as fh:
                if fh.read().strip() != "connected":
                    continue
        except OSError:
            continue
        out.append((name, "eDP" not in name and "LVDS" not in name and "DSI" not in name))
    return out


def _connector_rates(name):
    try:
        with open(os.path.join(DRM_DIR, name, "edid"), "rb") as fh:
            return _edid_rates(fh.read())
    except OSError:
        return None


# The refresh rates gamescope can really switch the built-in screen to (without VRR). gamescope's own
# display configs list them per panel, and Steam's refresh rate slider gets the same list from
# gamescope. They need not be a range: the Legion Go S LCD has 52-70 and 102-120 Hz, nothing in
# between (gamescope scripts/00-gamescope/displays/lenovo.legiongos.lcd.lua). A rate outside the list
# (e.g. 80 Hz) left gamescope at the lowest one (52 Hz). Read from the same files gamescope reads,
# matched to the panel by its EDID like gamescope does (vendor, model, product, data string).
GAMESCOPE_SCRIPT_DIRS = ("/usr/share/gamescope", "/etc/gamescope",
                         os.path.join(decky.DECKY_USER_HOME, ".config", "gamescope"))


def _edid_identity(edid: bytes) -> dict:
    v = edid[8] << 8 | edid[9]
    ident = {"vendor": "".join(chr(((v >> s) & 0x1F) + 64) for s in (10, 5, 0)),
             "product": edid[10] | edid[11] << 8, "model": "", "data_string": ""}
    for off in (54, 72, 90, 108):
        d = edid[off:off + 18]
        if len(d) == 18 and d[0] == 0 and d[1] == 0 and d[3] in (0xFC, 0xFE):
            text = d[5:18].split(b"\n")[0].decode("ascii", "replace").strip()
            ident["model" if d[3] == 0xFC else "data_string"] = text
    return ident


def _lua_fields(text: str, key: str) -> dict:
    out = {}
    for m in re.finditer(key + r'\s*(?:==|=)\s*(?:"([^"]*)"|(0[xX][0-9A-Fa-f]+|\d+))', text):
        out[m.group(1)] = m.group(2) if m.group(2) is not None else int(m.group(3), 0)
    return out


def _lua_displays(text: str):
    """(refresh rates, [panel match fields]) of each known display in a gamescope config file."""
    text = re.sub(r"--[^\n]*", "", text)  # comments
    tables = {m.group(1): [int(x) for x in re.findall(r"\d+", m.group(2))]
              for m in re.finditer(r"local\s+(\w+)\s*=\s*\{([\d\s,]*)\}", text)}
    for block in re.split(r"known_displays\.\w+\s*=", text)[1:]:
        m = re.search(r"dynamic_refresh_rates\s*=\s*(?:\{([\d\s,]*)\}|(\w+))", block)
        if not m:
            continue
        rates = [int(x) for x in re.findall(r"\d+", m.group(1))] if m.group(1) is not None else tables.get(m.group(2))
        if not rates:
            continue
        matches = [_lua_fields(e.group(1), r"\b(vendor|model|product|data_string)")
                   for e in re.finditer(r"\{([^{}]*\bvendor\s*=[^{}]*)\}", block)]
        matches += [_lua_fields(e.group(0), r"display\.(vendor|model|product|data_string)")
                    for e in re.finditer(r"display\.vendor\s*==[^\n]*", block)]
        yield sorted(set(rates)), [f for f in matches if f]


def gamescope_rates(edid: bytes) -> list:
    """The refresh rates gamescope lists for this panel ([]: none listed). Later files win, as in
    gamescope (alphabetical order, /etc and the user's config after /usr/share)."""
    if len(edid) < 128:
        return []
    ident = _edid_identity(edid)
    found = []
    for base in GAMESCOPE_SCRIPT_DIRS:
        files = []
        for root, _dirs, names in os.walk(base):
            files += [os.path.join(root, n) for n in names if n.endswith(".lua")]
        for path in sorted(files):
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            except OSError:
                continue
            for rates, matches in _lua_displays(text):
                if any(all(ident.get(k) == v for k, v in m.items()) for m in matches):
                    found = [r for r in rates if 10 <= r <= 1000]
    return found


def builtin_rates() -> list:
    """The built-in screen's refresh rates ([] without one, e.g. a Steam Machine, or unreadable):
    the ones gamescope lists for the panel, else the range in its EDID (the Deck: its known range)."""
    if DECK_RATES:
        lo, hi = DECK_RATES
        return list(range(lo, hi + 1))
    for name, external in _connectors():
        if external:
            continue
        try:
            with open(os.path.join(DRM_DIR, name, "edid"), "rb") as fh:
                edid = fh.read()
        except OSError:
            continue
        listed = gamescope_rates(edid)
        if listed:
            return listed
        r = _edid_rates(edid)
        if r:
            return list(range(r[0], r[1] + 1))
    return []


_display_cache = {"at": 0.0, "info": None}


def display_info() -> dict:
    """The display that shows the game, checked now (at most every 2 s: it is asked often).
    external: not the built-in screen (also a Steam Machine's TV); rates: its refresh rates (an
    external display: the one it runs at); max_hz: the highest (0: unknown); builtin_rates: the
    built-in screen's, for Steam's settings."""
    if _display_cache["info"] is None or time.time() - _display_cache["at"] > 2:
        _display_cache["info"] = _display_info()
        _display_cache["at"] = time.time()
    return copy.deepcopy(_display_cache["info"])


def _display_info() -> dict:
    builtin = builtin_rates()
    ext = [name for name, external in _connectors() if external]
    if not ext:
        return {"external": False, "rates": builtin, "max_hz": builtin[-1] if builtin else 0,
                "builtin_rates": builtin}
    hz = _xprop_root("GAMESCOPE_DISPLAY_REFRESH_RATE_FEEDBACK") or 0
    if not 10 <= hz <= 1000:
        hz = max((r[1] for r in map(_connector_rates, ext) if r), default=0)
    return {"external": True, "rates": [hz] if hz else [], "max_hz": hz, "builtin_rates": builtin}


def refresh_rates(model=None):
    """The refresh rates of the display that shows the game, checked now (see display_info)."""
    return display_info()["rates"]


def default_fps(model=None):
    """A game that is turned on for the first time starts at the display's highest refresh rate, like
    Steam's own frame limit: nothing changes until the user lowers it (60 while it is unknown)."""
    return display_info()["max_hz"] or 60


def valid_appid(appid):
    appid = str(appid).strip()
    if not appid.isdigit():
        raise ValueError(f"not an app id: {appid!r}")
    return str(int(appid))


def mangohud_layer():
    """The manifest of an installed MangoHud Vulkan layer, or None."""
    for d in LAYER_DIRS:
        try:
            for f in sorted(os.listdir(d)):
                if "mangohud" in f.lower() and f.endswith(".json"):
                    return os.path.join(d, f)
        except OSError:
            continue
    return None


def _chown_user(*paths):
    """Decky may run the backend as root: files in the user's home belong to the user."""
    if os.geteuid() != 0:
        return
    try:
        st = os.stat(HOME)
    except OSError:
        return
    for p in paths:
        try:
            os.chown(p, st.st_uid, st.st_gid)
        except OSError:
            pass


def _clean(s, model):
    """A complete, valid settings entry (enabled, fps, method)."""
    s = s if isinstance(s, dict) else {}
    try:
        fps = s.get("fps")
        fps = int(round(float(fps))) if fps is not None else default_fps(model)
    except (TypeError, ValueError):
        fps = default_fps(model)
    method = s.get("method") if s.get("method") in METHODS else "early"
    return {"enabled": bool(s.get("enabled", False)), "fps": max(10, min(fps, 240)), "method": method}


def conf_path(appid):
    return os.path.join(CONF_DIR, f"{valid_appid(appid)}.conf")


def launch_part(appid):
    """What the frontend puts in front of %command% in the game's launch options."""
    return f"MANGOHUD=1 MANGOHUD_CONFIGFILE={conf_path(appid)}"


def conf_text(name, limit, method):
    return (
        f"# Decky Mango Limiter - {name}\n"
        "# Written by the plugin (changes here are overwritten). fps_limit=0: no limit.\n"
        "no_display\n"
        f"fps_limit={int(limit)}\n"
        f"fps_limit_method={method}\n"
    )


def write_in_place(path, text):
    """Writes the file in place (not by replacing it): MangoHud watches it for changes."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            if fh.read() == text:
                return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    _chown_user(os.path.dirname(path), path)
    return True


def other_limiter(appid):
    """What Decky Smooth Frames or Decky LS does in this game (for the panel): its name, the limit of
    the real frames, the frames per second on screen and whether it generates frames now."""
    for g in shared_game(PLUGIN_ID, appid):
        if g.get("frame_generation") or (g.get("limit") or 0) > 0:
            return {"name": g.get("name") or g.get("plugin"), "limit": int(g.get("limit") or 0),
                    "output": int(g.get("output") or 0), "frame_generation": bool(g.get("frame_generation"))}
    return None


def frame_generation_by(appid):
    """Decky Smooth Frames or Decky LS generating frames in this game, or holding its real frames in
    Compare (frame generation paused, the limit stays): they limit it and set Steam's refresh rate
    themselves. In Compare the Mango Limiter must stay out too, else both set the refresh rate."""
    for g in shared_game(PLUGIN_ID, appid):
        if g.get("frame_generation") or (g.get("limit") or 0) > 0:
            return g.get("name") or g.get("plugin")
    return None


SETTINGS_VERSION = 2


class Store:
    """settings.json: {"version": 2, "games": {appid: {...}}, "attached": {appid: name}}.
    "games" holds each game's settings (on/off, frame rate, method); a game without an entry is off.
    "attached": the games whose launch options carry the limiter.
    Up to 1.0.x there were global settings for every game without its own profile (version 1). They
    are gone: each game is on or off by itself (owner's decision, 1.1.0).
    "default_profile" (1.2.7) is no global limit: a game turned on for the first time copies it when it
    starts, and the copy is its own from then on ("own": True). It holds only what the user changed;
    without a frame rate a new game starts at the screen's highest refresh rate."""

    def __init__(self, model=None):
        self.model = model
        self.data = {"version": SETTINGS_VERSION, "games": {}, "attached": {}, "steam_auto": True, "gl": {},
                     "default_profile": {}}

    def load(self):
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            raw = {}
        self.data["games"] = {}
        for appid, g in (raw.get("games") or {}).items():
            if str(appid).isdigit() and isinstance(g, dict):
                self.data["games"][str(appid)] = {**_clean(g, self.model), "name": str(g.get("name") or ""),
                                                 "own": g.get("own", True) is not False}
        self.data["attached"] = {str(a): str(n) for a, n in (raw.get("attached") or {}).items() if str(a).isdigit()}
        if raw and int(raw.get("version") or 1) < SETTINGS_VERSION:
            # from 1.0.x: every game that carries the limiter and followed the global settings
            # keeps them as its own, so nothing changes for it
            old = _clean(raw.get("global"), self.model)
            for appid, name in self.data["attached"].items():
                self.data["games"].setdefault(appid, {**old, "name": name, "own": True})
        self.data["version"] = SETTINGS_VERSION
        # games that draw with OpenGL: MangoHud joins them through its "mangohud" command
        self.data["gl"] = {str(a): str(n) for a, n in (raw.get("gl") or {}).items() if str(a).isdigit()}
        self.data["steam_auto"] = raw.get("steam_auto", True) is not False
        self.data["default_profile"] = self._clean_default(raw.get("default_profile"))

    # --- the default profile
    def _clean_default(self, d):
        d = d if isinstance(d, dict) else {}
        out = {}
        if isinstance(d.get("fps"), (int, float)) and not isinstance(d["fps"], bool):
            out["fps"] = _clean(d, self.model)["fps"]
        if d.get("method") in METHODS and d["method"] != "early":
            out["method"] = d["method"]
        return out

    def default_profile(self):
        """fps None: the screen's highest refresh rate."""
        d = self.data["default_profile"]
        return {"fps": d.get("fps"), "method": d.get("method", "early")}

    def set_default_profile(self, fps, method):
        self.settle()  # games started meanwhile keep the default profile they started with
        self.data["default_profile"] = self._clean_default({"fps": fps, "method": method})
        d = self.default_profile()
        for g in self.data["games"].values():
            if not g["own"]:
                g.update(fps=d["fps"] or default_fps(self.model), method=d["method"])

    def settle(self):
        """A game without its own profile that now runs with the limiter has one from here on."""
        changed = False
        for appid, g in self.data["games"].items():
            if not g["own"] and g["enabled"] and started_with(game_processes(appid)):
                g["own"] = changed = True
        return changed

    def save(self):
        os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=2)
        os.replace(tmp, SETTINGS_FILE)

    # --- what applies to a game
    def effective(self, appid):
        """The game's settings; "profile": False for a game without any (it is off). "own": the settings
        are its own (else they follow the default profile until it starts)."""
        g = self.data["games"].get(appid)
        return {**(g if g else {**_clean({"enabled": False, "fps": default_fps(self.model)}, self.model), "own": False}),
                "profile": bool(g)}

    def game_view(self, appid, name=""):
        appid = valid_appid(appid)
        e = self.effective(appid)
        name = name or (self.data["games"].get(appid) or {}).get("name") or self.data["attached"].get(appid, "")
        return {"appid": appid, "name": name, "enabled": e["enabled"], "fps": e["fps"], "method": e["method"],
                "profile": e["profile"], "own": e["own"], "attached": appid in self.data["attached"], "part": launch_part(appid),
                "gl": appid in self.data["gl"]}

    def limit_for(self, appid):
        """(fps limit written into the game's MangoHud file, why it is 0)."""
        e = self.effective(appid)
        if not running():
            return 0, "plugin_off"
        if not e["enabled"]:
            return 0, "off"
        if anti_cheat_blocked(appid):
            return 0, "anti_cheat"
        if frame_generation_by(appid):
            return 0, "frame_generation"
        return e["fps"], ""

    # --- writing
    def write_configs(self):
        """Every attached game's MangoHud file, and the shared status for the other plugins."""
        games = {}
        for appid, name in self.data["attached"].items():
            limit, _ = self.limit_for(appid)
            write_in_place(conf_path(appid), conf_text(name or appid, limit, self.effective(appid)["method"]))
            if limit > 0:
                games[appid] = {"frame_generation": False, "limit": limit, "output": limit}
        shared_write(PLUGIN_ID, PLUGIN_NAME, games)

    def release_all(self):
        """No limit in any game (the plugin stops): fps_limit=0 everywhere."""
        for appid, name in self.data["attached"].items():
            try:
                write_in_place(conf_path(appid), conf_text(name or appid, 0, self.effective(appid)["method"]))
            except OSError:
                pass


_RUNNING = {"on": False}


def external_display():
    """True while an external display is connected (the Deck then shows games there)."""
    try:
        for name in os.listdir("/sys/class/drm"):
            if "-" not in name or "eDP" in name or "Writeback" in name:
                continue
            with open(os.path.join("/sys/class/drm", name, "status"), encoding="utf-8") as fh:
                if fh.read().strip() == "connected":
                    return True
    except OSError:
        pass
    return False


_x_env_cache = {"at": 0.0, "env": None}


def _x_env():
    """Cached for a minute (it scans /proc)."""
    if _x_env_cache["env"] is None or time.time() - _x_env_cache["at"] > 60:
        _x_env_cache["env"] = _x_env_scan()
        _x_env_cache["at"] = time.time()
    return _x_env_cache["env"]


def _x_env_scan():
    """DISPLAY and XAUTHORITY of the running Steam client: gamescope's X server lets only clients
    with its key reach the root window, and Decky's backend does not have them in its environment."""
    env = dict(os.environ, DISPLAY=":0", LD_LIBRARY_PATH="")
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return env
    for pid in pids:
        try:
            with open(f"/proc/{pid}/comm", encoding="utf-8") as fh:
                if fh.read().strip() != "steam":
                    continue
            with open(f"/proc/{pid}/environ", "rb") as fh:
                pairs = [kv.split(b"=", 1) for kv in fh.read().split(b"\0") if b"=" in kv]
        except OSError:
            continue
        found = {k.decode(errors="replace"): v.decode(errors="replace") for k, v in pairs}
        if found.get("DISPLAY"):
            # also gamescope's Wayland socket, for gamescopectl
            for key in ("DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "GAMESCOPE_WAYLAND_DISPLAY"):
                if found.get(key):
                    env[key] = found[key]
            break
    return env


def _xprop_root(atom):
    """A number from a property of gamescope's root window (None if not set or not readable)."""
    try:
        r = subprocess.run(["xprop", "-root", atom], capture_output=True, text=True, env=_x_env(), timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"=\s*(\d+)", r.stdout)
    return int(m.group(1)) if r.returncode == 0 and m else None


_gs_last = {"hz": 0, "at": 0.0}


def enforce_gamescope(hz):
    """Makes the screen run at hz. Seen on the Deck: Steam took the refresh rate (its menu, its
    state), but gamescope kept the screen at the rate of Steam's last frame limit. gamescope does
    not take the screen's refresh rate from Steam's settings but from the "app refresh cycle" Steam
    hands it (gamescope's set_app_target_refresh_cycle: the highest refresh rate that is a multiple
    of it), and Steam did not hand it a new one. gamescope's own command for exactly that,
    debug_set_fps_limit, sets it directly (through gamescopectl, which comes with gamescope). Its
    frame cap then equals the refresh rate, above MangoHud's limit, so it never limits.
    Only when the screen runs at another rate; at most every 5 s for the same rate."""
    if not hz:
        return []
    output = _xprop_root("GAMESCOPE_DISPLAY_REFRESH_RATE_FEEDBACK")
    if output == hz:
        _gs_last["hz"] = hz
        return []
    if _gs_last["hz"] == hz and time.time() - _gs_last["at"] < 5:
        return []
    _gs_last.update(hz=hz, at=time.time())
    try:
        r = subprocess.run(["gamescopectl", "debug_set_fps_limit", str(int(hz))], capture_output=True, text=True,
                           env=_x_env(), timeout=5)
        out = (r.stdout + r.stderr).strip().replace("\n", " ")[:300]
        return [f"screen {output} Hz -> gamescopectl debug_set_fps_limit {hz} (exit {r.returncode}{': ' + out if out else ''})"]
    except (OSError, subprocess.TimeoutExpired) as e:
        return [f"gamescopectl failed: {e}"]


def gamescope_state():
    """What gamescope really does: the refresh rate Steam asked it for and its frame limit."""
    return {"refresh": _xprop_root("GAMESCOPE_DYNAMIC_REFRESH"), "fps_limit": _xprop_root("GAMESCOPE_FPS_LIMIT"),
            # the refresh rate the screen really runs at now (gamescope publishes it after a switch)
            "output": _xprop_root("GAMESCOPE_DISPLAY_REFRESH_RATE_FEEDBACK")}


def running():
    return _RUNNING["on"]


# ------------------------------------------------------------------------------------- live state

def game_processes(appid):
    """Process ids of the game (Steam starts it with SteamAppId / SteamGameId set). A non-Steam game
    (shortcut) gets SteamGameId = its 64-bit game id: (app id << 32) | 0x02000000."""
    keys = (f"SteamAppId={appid}".encode(), f"SteamGameId={appid}".encode(),
            f"SteamGameId={(int(appid) << 32) | 0x02000000}".encode())
    pids = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/environ", "rb") as fh:
                env = fh.read().split(b"\0")
        except OSError:
            continue
        if any(k in env for k in keys):
            pids.append(int(d))
    return pids


def remove_stale_confs(attached):
    """Deletes the MangoHud files of games that no longer carry the launch option and do not run
    (a running game keeps its file: MangoHud in it follows that file)."""
    try:
        names = os.listdir(CONF_DIR)
    except OSError:
        return
    for fname in names:
        appid = fname[:-5] if fname.endswith(".conf") else ""
        if not appid.isdigit() or appid in attached or game_processes(appid):
            continue
        try:
            os.remove(os.path.join(CONF_DIR, fname))
        except OSError:
            pass


def started_with(pids, marker=b"decky-mango-limiter"):
    """Whether the game was started with the limiter's launch option (its MangoHud file), or with
    marker in its environment."""
    for pid in pids:
        try:
            with open(f"/proc/{pid}/environ", "rb") as fh:
                if marker in fh.read():
                    return True
        except OSError:
            continue
    return False


# Processes that belong to a game's start but do not draw it: Steam's and the runtime's, Proton's
# and Wine's own programs. Seen with Grand Mountain Adventure (Proton, OpenGL): MangoHud was in
# Wine's explorer.exe and xalia.exe (they load Vulkan on the side), not in the game, so counting
# every process made the game look limited and kept the OpenGL check from running.
_HELPER_NAMES = {"reaper", "wineserver", "python", "python3", "steam.exe", "explorer.exe", "services.exe",
                 "winedevice.exe", "plugplay.exe", "svchost.exe", "rpcss.exe", "tabtip.exe", "xalia.exe",
                 "conhost.exe", "start.exe", "rundll32.exe", "winemenubuilder", "wine", "wine64",
                 "wine-preloader", "wine64-preloader", "sh", "bash", "gamemoderun", "mangohud", "env"}
_HELPER_PREFIXES = ("srt-", "pv-", "steam-runtime", "pressure-vessel", "steamwebhelper", "gamescope")


def _proc_info(pid):
    """(name, command line, mapped files) of a process, or None."""
    try:
        with open(f"/proc/{pid}/comm", "r", errors="replace") as fh:
            comm = fh.read().strip().lower()
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            cmd = fh.read().replace(b"\0", b" ").decode(errors="replace").lower()
        with open(f"/proc/{pid}/maps", "r", errors="replace") as fh:
            maps = fh.read()
    except OSError:
        return None
    return comm, cmd, maps


def _is_helper(comm, cmd):
    return (comm in _HELPER_NAMES or comm.startswith(_HELPER_PREFIXES) or "\\windows\\system32\\" in cmd
            or "xalia" in cmd)


def game_drawers(pids):
    """The game's own processes (without the helpers above): [(pid, command line, mapped files)]."""
    out = []
    for pid in pids:
        info = _proc_info(pid)
        if info and not _is_helper(info[0], info[1]):
            out.append((pid, info[1], info[2]))
    return out


def graphics_apis(pids):
    """(OpenGL in use, Vulkan in use) by the game's own processes, from the libraries they mapped.
    Under Proton every Wine process maps libGL, so there OpenGL means Wine's opengl32."""
    gl = vk = False
    for _pid, cmd, maps in game_drawers(pids):
        vk = vk or "libvulkan.so" in maps
        if ".exe" in cmd:
            gl = gl or "opengl32" in maps
        else:
            gl = gl or any(lib in maps for lib in ("libGLX", "libGL.so", "libEGL.so", "libOpenGL.so"))
    return gl, vk


def mangohud_command():
    """MangoHud's "mangohud" command (OpenGL games), if installed with MangoHud."""
    return shutil.which("mangohud") or ("/usr/bin/mangohud" if os.path.exists("/usr/bin/mangohud") else None)


def mangohud_loaded(pids):
    """Whether MangoHud is in one of the game's own processes (not only in a helper, see above)."""
    return any("libMangoHud" in maps for _pid, _cmd, maps in game_drawers(pids))


# ------------------------------------------------------------------------------------- plugin

class Plugin:
    store: Store

    async def _main(self):
        asyncio.get_running_loop().create_task(self._mangohud_flatpak_auto())
        self.model = _deck_model()
        self.store = Store(self.model)
        self.store.load()
        _RUNNING["on"] = True
        try:
            os.makedirs(CONF_DIR, exist_ok=True)
            _chown_user(CONF_DIR)
            self.store.write_configs()
            remove_stale_confs(self.store.data["attached"])
        except Exception as err:  # noqa: BLE001
            decky.logger.error(f"startup write failed: {err}")
        self.task = asyncio.get_running_loop().create_task(self._beat())
        decky.logger.info("Decky Mango Limiter ready")

    async def _beat(self):
        """Every 2 s: the MangoHud files follow the settings, anti-cheat allowances and what the
        other plugins do; the shared status tells them where the Mango Limiter limits."""
        while True:
            await asyncio.sleep(2)
            try:
                if await self._run(self.store.settle):
                    await self._run(self.store.save)
                await self._run(self.store.write_configs)
            except Exception as err:  # noqa: BLE001
                decky.logger.error(f"update: {err}")

    async def _unload(self):
        task = getattr(self, "task", None)
        if task:
            task.cancel()
        _RUNNING["on"] = False
        try:
            self.store.release_all()  # without the plugin no game is limited
        except Exception as err:  # noqa: BLE001
            decky.logger.error(f"release: {err}")
        shared_remove(PLUGIN_ID)

    async def _uninstall(self):
        # Also called on updates, so the settings stay. Games keep the launch option until
        # "Delete all game profiles"; their MangoHud files say fps_limit=0 (see _unload).
        shared_remove(PLUGIN_ID)

    # --- MangoHud for Flatpak apps (lumen-tools mangohud flatpak block)
    async def _mangohud_flatpak_auto(self):
        """Once after the plugin starts (when the network is likely up): the automatic check."""
        await asyncio.sleep(90)
        try:
            r = await asyncio.get_running_loop().run_in_executor(None, flatpak_mangohud_check)
            decky.logger.info("MangoHud for Flatpak apps: %s", r.get("text"))
        except Exception as err:  # noqa: BLE001
            decky.logger.error(f"MangoHud for Flatpak apps: {err}")

    async def mangohud_flatpak_state(self) -> dict:
        return flatpak_mangohud_state()

    async def check_mangohud_flatpak(self) -> dict:
        """The "Check now" button: checks at once."""
        r = await asyncio.get_running_loop().run_in_executor(None, lambda: flatpak_mangohud_check(force=True))
        decky.logger.info("MangoHud for Flatpak apps (checked by hand): %s", r.get("text"))
        return r

    async def _run(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(None, fn, *args)

    def _save_and_write(self):
        self.store.save()
        self.store.write_configs()
        remove_stale_confs(self.store.data["attached"])

    def _release(self, appid):
        """The launch option left the game: no limit at once. A running game keeps MangoHud (loaded at
        its start) and its file, so the limit can come back without a restart; deleting the file would
        leave MangoHud with the last limit. The file goes once the game has ended."""
        path = conf_path(appid)
        if os.path.exists(path):
            write_in_place(path, conf_text(self.store.game_view(appid)["name"] or appid, 0,
                                           self.store.effective(appid)["method"]))

    # --- information
    async def get_info(self) -> dict:
        layer = await self._run(mangohud_layer)
        display = await self._run(display_info)
        return {"model": self.model, "refresh_rates": display["rates"], "default_fps": display["max_hz"] or 60,
                "display": display,
                "layer": layer, "conf_dir": CONF_DIR}

    # --- one game
    async def installed_games(self) -> list:
        """The installed Steam games, for "Manually activate for game"."""
        return await self._run(installed_games)

    async def game_check(self, appid) -> dict:
        """Before a game is turned on from the list: whether it uses anti-cheat and the user allowed it,
        and whether another lumen-tools plugin limits it."""
        appid = valid_appid(appid)
        return {"anti_cheat": await self._run(has_anti_cheat, appid),
                "anti_cheat_allowed": await self._run(anti_cheat_allowed, appid),
                # Decky Smooth Frames or Decky LS limits this game (the Mango Limiter stays out)
                "frame_generation_by": await self._run(frame_generation_by, appid) or ""}

    async def get_game(self, appid: str, name: str = "") -> dict:
        return self.store.game_view(appid, name)

    async def set_game(self, appid: str, name: str, enabled: bool, fps: float, method: str, own: bool = True) -> dict:
        """own False: turned on in the list before the start; the settings follow the default profile
        until the game starts."""
        appid = valid_appid(appid)
        self.store.data["games"][appid] = {**_clean({"enabled": enabled, "fps": fps, "method": method}, self.model),
                                           "name": name, "own": bool(own)}
        await self._run(self._save_and_write)
        return self.store.game_view(appid, name)

    async def delete_game(self, appid: str) -> dict:
        """Deletes the game's profile and turns the limiter off for it, at once in a running game."""
        appid = valid_appid(appid)
        g = self.store.data["games"].pop(appid, None)
        self.store.data["attached"].pop(appid, None)
        await self._run(self._release, appid)
        await self._run(self._save_and_write)
        return self.store.game_view(appid, (g or {}).get("name", ""))

    async def profiles(self) -> list:
        """The games with settings: [{"appid", "name", "own"}]."""
        return [{"appid": a, "name": g["name"], "own": g["own"]} for a, g in self.store.data["games"].items()]

    async def get_default_profile(self) -> dict:
        return self.store.default_profile()

    async def set_default_profile(self, fps, method: str) -> dict:
        """What a game without its own profile starts with. fps None: the highest refresh rate."""
        await self._run(self.store.set_default_profile, fps, method)
        await self._run(self._save_and_write)
        return self.store.default_profile()

    async def attached(self, appid: str, name: str, on: bool) -> dict:
        """The frontend added (on) or removed the limiter's launch option for this game."""
        appid = valid_appid(appid)
        if on:
            self.store.data["attached"][appid] = name or self.store.data["attached"].get(appid, "")
        else:
            self.store.data["attached"].pop(appid, None)
            await self._run(self._release, appid)
        await self._run(self._save_and_write)
        return self.store.game_view(appid, name)

    async def attached_games(self, alone: bool = False) -> dict:
        """Games that carry the limiter's launch option: the ones the plugin added it to, and the
        ones Steam's settings still show it for (also when the plugin's own list was lost).
        alone: only games where the Mango Limiter is on alone (not those Decky Smooth Frames or
        Decky LS limit; it takes itself out of them at their next start)."""
        games = dict(self.store.data["attached"])
        for appid in await self._run(games_with_launch_option_part, "decky-mango-limiter"):
            games.setdefault(appid, "")
        if alone:
            games = {a: n for a, n in games.items() if not await self._run(frame_generation_by, a)}
        return games

    async def log(self, message: str) -> None:
        """A line from the frontend in the plugin's log (Decky: logs/decky-mango-limiter)."""
        decky.logger.info("frontend: %s", str(message)[:2000])

    # --- Steam's frame limit and refresh rate, set by the frontend to fit the limit
    async def get_steam_auto(self) -> bool:
        return self.store.data["steam_auto"]

    async def set_steam_auto(self, on: bool) -> bool:
        self.store.data["steam_auto"] = bool(on)
        await self._run(self.store.save)
        return self.store.data["steam_auto"]

    async def steam_target(self, appid: str) -> dict:
        """What Steam's Performance settings should do for the running game: the limit MangoHud
        holds there (0: none), whether the frontend may set them, and whether an external display
        is in use (its refresh rates are left alone)."""
        appid = valid_appid(appid)
        limit, _why = self.store.limit_for(appid)
        if limit > 0:
            # only once MangoHud really limits the game (from its first start with the launch option)
            pids = await self._run(game_processes, appid)
            if not pids or not await self._run(mangohud_loaded, pids):
                limit = 0
        return {"limit": limit, "auto": self.store.data["steam_auto"],
                "external": await self._run(external_display)}

    async def gamescope_state(self) -> dict:
        return await self._run(gamescope_state)

    async def enforce_gamescope(self, hz: int) -> list:
        done = await self._run(enforce_gamescope, int(hz or 0))
        if done:
            decky.logger.info("gamescope set: %s", ", ".join(done))
        return done

    async def graphics(self, appid: str) -> dict:
        """What the running game draws with (from the libraries its processes mapped)."""
        appid = valid_appid(appid)
        pids = await self._run(game_processes, appid)
        gl, vk = await self._run(graphics_apis, pids) if pids else (False, False)
        return {"running": bool(pids), "opengl": gl, "vulkan": vk,
                "mangohud_command": bool(await self._run(mangohud_command))}

    async def set_gl(self, appid: str, name: str, on: bool) -> dict:
        """The game draws with OpenGL: its launch option gets MangoHud's command (or no longer)."""
        appid = valid_appid(appid)
        if on:
            self.store.data["gl"][appid] = name
        else:
            self.store.data["gl"].pop(appid, None)
        await self._run(self.store.save)
        return self.store.game_view(appid, name)

    async def plugins_running(self) -> list:
        """The other lumen-tools plugins that run now (their shared status is fresh)."""
        return sorted({d.get("plugin") for d in await self._run(shared_read, PLUGIN_ID)})

    async def get_live(self, appid: str) -> dict:
        appid = valid_appid(appid)
        pids = await self._run(game_processes, appid)
        limit, why = self.store.limit_for(appid)
        loaded = await self._run(mangohud_loaded, pids) if pids else False
        gl = vk = False
        if pids and not loaded:
            gl, vk = await self._run(graphics_apis, pids)
        return {
            "running": bool(pids),
            "loaded": loaded,
            # started with the launch option (else MangoHud cannot be in it yet)
            "with_option": await self._run(started_with, pids) if pids else False,
            # started through MangoHud's command (OpenGL launch option)
            "with_gl": await self._run(started_with, pids, b"DECKY_MANGO_LIMITER_GL=1") if pids else False,
            # draws with OpenGL only: the Vulkan layer cannot join, MangoHud's command can
            "opengl": gl and not vk,
            "mangohud_command": bool(await self._run(mangohud_command)),
            "limit": limit,
            "why": why,
            "anti_cheat": await self._run(has_anti_cheat, appid),
            "anti_cheat_ok": await self._run(anti_cheat_allowed, appid),
            "frame_generation_by": await self._run(frame_generation_by, appid),
            "other": await self._run(other_limiter, appid),
            "external": await self._run(external_display),
        }

    # --- anti-cheat (shared with the other lumen-tools plugins)
    async def set_anti_cheat_allowed(self, appid: str, allow: bool) -> bool:
        appid = valid_appid(appid)
        await self._run(set_anti_cheat_allowed, appid, bool(allow))
        await self._run(self.store.write_configs)
        return await self._run(anti_cheat_allowed, appid)

    async def anti_cheat_allowed_count(self) -> int:
        return len(await self._run(anti_cheat_allowed_games))

    async def reset_anti_cheat(self) -> int:
        n = await self._run(reset_anti_cheat)
        await self._run(self.store.write_configs)
        return n
