"""Tests the backend without a Steam Deck: a fake decky module, a temporary home.
usage: python3 tests/test_backend.py"""
import asyncio
import json
import importlib.util
import os
import sys
import tempfile
import types

home = tempfile.mkdtemp()
fake = types.ModuleType("decky")
fake.DECKY_USER_HOME = home
fake.DECKY_PLUGIN_SETTINGS_DIR = os.path.join(home, "settings")
fake.logger = types.SimpleNamespace(info=print, error=print, warning=print)
sys.modules["decky"] = fake
spec = importlib.util.spec_from_file_location("main", os.path.join(os.path.dirname(__file__), "..", "main.py"))
main = importlib.util.module_from_spec(spec)
spec.loader.exec_module(main)

ok = True


def check(cond, text):
    global ok
    print(("PASS " if cond else "FAIL ") + text)
    ok = ok and bool(cond)


def conf(appid):
    with open(main.conf_path(appid)) as fh:
        return fh.read()


p = main.Plugin()
asyncio.run(p._main())
p.task.cancel()
run = asyncio.run

g = run(p.get_game("570", "Dota 2"))
check(not g["enabled"] and not g["profile"] and g["fps"] == 60 and g["method"] == "early",
      "a game never turned on: off (turned on, it starts at the screen's highest rate, 60 on the LCD Deck, early)")
check(main.launch_part("570") == f"MANGOHUD=1 MANGOHUD_CONFIGFILE={home}/.config/decky-mango-limiter/570.conf", "launch option part")

run(p.attached("570", "Dota 2", True))
check("fps_limit=0\n" in conf("570"), "attached but off: fps_limit=0")
run(p.set_game("570", "Dota 2", True, 40, "early"))
check("fps_limit=40\n" in conf("570") and "fps_limit_method=early\n" in conf("570") and "no_display\n" in conf("570"),
      "on: MangoHud file with the game's limit, early, no display")
run(p.set_game("570", "Dota 2", True, 30, "late"))
check("fps_limit=30\n" in conf("570") and "fps_limit_method=late\n" in conf("570"), "change reaches the game's file")
run(p.set_game("570", "Dota 2", False, 30, "late"))
check("fps_limit=0\n" in conf("570"), "limit off: fps_limit=0 (MangoHud stays loaded, no limit)")
check(run(p.get_game("570", ""))["fps"] == 30, "off keeps the frame rate for the next time")
run(p.set_game("570", "Dota 2", True, 40, "early"))

# the file is changed in place (MangoHud watches it)
ino = os.stat(main.conf_path("570")).st_ino
run(p.set_game("570", "Dota 2", True, 35, "early"))
check(os.stat(main.conf_path("570")).st_ino == ino, "file written in place (same inode)")

# the game's own processes: MangoHud only in Wine's helpers (Grand Mountain Adventure, Proton, OpenGL)
fake_procs = {
    1: ("explorer.exe", "c:\\windows\\system32\\explorer.exe /desktop", "libGL.so.1 libvulkan.so.1 libMangoHud.so"),
    2: ("xalia.exe", "\\\\?\\z:\\...\\xalia\\xalia.exe", "libvulkan.so.1 libMangoHud.so"),
    3: ("gma_wonderlands", "d:\\steamapps\\common\\gma wonderlands\\gma_wonderlands.exe", "libGL.so.1 opengl32.dll opengl32.so"),
    4: ("services.exe", "c:\\windows\\system32\\services.exe", "libGL.so.1"),
}
real_info = main._proc_info
main._proc_info = lambda pid: fake_procs.get(pid)
check(not main.mangohud_loaded([1, 2, 3, 4]), "MangoHud only in Wine's helpers: not loaded in the game")
check(main.graphics_apis([1, 2, 3, 4]) == (True, False), "the game draws with OpenGL (Wine's opengl32), no Vulkan")
fake_procs[5] = ("game.exe", "c:\\game\\game.exe", "libGL.so.1 d3d11.dll dxgi.dll winevulkan.so libvulkan.so.1 libMangoHud.so")
check(main.mangohud_loaded([1, 5]) and main.graphics_apis([4, 5]) == (False, True),
      "a DXVK game: MangoHud in it, Vulkan, no OpenGL (libGL alone does not count under Proton)")
fake_procs[6] = ("hotlinegl", "/games/hotline/hotlinegl", "libGL.so.1 libGLX.so.0")
check(main.graphics_apis([6]) == (True, False), "a native OpenGL game")
main._proc_info = real_info

# anti-cheat: game folder with BattlEye
lib = os.path.join(home, ".local/share/Steam/steamapps")
os.makedirs(os.path.join(lib, "common/Game/BattlEye"))
open(os.path.join(lib, "appmanifest_1238810.acf"), "w").write('"installdir" "Game"\n')
run(p.attached("1238810", "Battlefield", True))
run(p.set_game("1238810", "Battlefield", True, 35, "early"))
check("fps_limit=0\n" in conf("1238810"), "anti-cheat game: no limit until allowed")
run(p.set_anti_cheat_allowed("1238810", True))
check("fps_limit=35\n" in conf("1238810"), "allowed: limited")
check(run(p.reset_anti_cheat()) == 1 and "fps_limit=0\n" in conf("1238810"), "reset: ignored again")

# another plugin generates frames in the game
main.shared_write("smooth-frames", "Decky Smooth Frames", {"570": {"frame_generation": True, "limit": 30, "output": 60}})
p.store.write_configs()
check("fps_limit=0\n" in conf("570"), "frame generation by Smooth Frames: the Mango Limiter steps back")
check(run(p.get_live("570"))["frame_generation_by"] == "Decky Smooth Frames", "live status names it")
check("570" not in run(p.attached_games(True)) and "570" in run(p.attached_games(False)),
      "Remove from all games counts only games with the Mango Limiter alone, but removes every entry")
check(run(p.get_live("570"))["other"] == {"name": "Decky Smooth Frames", "limit": 30, "output": 60, "frame_generation": True},
      "live status shows its limit and the frames on screen")
main.shared_write("smooth-frames", "Decky Smooth Frames", {"570": {"frame_generation": False, "limit": 30, "output": 30}})
p.store.write_configs()
check("fps_limit=0\n" in conf("570"), "Compare in Smooth Frames (real frames only, still limited): the Mango Limiter stays out")
main.shared_remove("smooth-frames")
p.store.write_configs()
check("fps_limit=35\n" in conf("570"), "frame generation off again: limited again")
mine = [d for d in main.shared_read("smooth-frames") if d.get("plugin") == "mango-limiter"]
check(mine and mine[0]["games"].get("570", {}).get("limit") == 35, "shared status: Steadyframe sees where we limit")

# "Manually activate for game": the installed games and the checks before a game is turned on
steam = os.path.join(home, ".local", "share", "Steam", "steamapps")
lib2 = os.path.join(home, "sdcard")
os.makedirs(steam, exist_ok=True)
os.makedirs(os.path.join(lib2, "steamapps"), exist_ok=True)
with open(os.path.join(steam, "libraryfolders.vdf"), "w") as fh:
    fh.write('"libraryfolders"\n{\n\t"1"\n\t{\n\t\t"path"\t\t"%s"\n\t}\n}\n' % lib2)
for folder, appid, name in ((steam, "1237970", "Titanfall 2"), (steam, "2805730", "Proton 9.0"),
                            (os.path.join(lib2, "steamapps"), "1237950", "STAR WARS Battlefront II")):
    with open(os.path.join(folder, f"appmanifest_{appid}.acf"), "w") as fh:
        fh.write('"AppState"\n{\n\t"appid"\t\t"%s"\n\t"name"\t\t"%s"\n}\n' % (appid, name))
games = run(p.installed_games())
check([g for g in games if g["appid"] != "1238810"]  # 1238810: the anti-cheat test's game, no name
      == [{"appid": "1237950", "name": "STAR WARS Battlefront II"}, {"appid": "1237970", "name": "Titanfall 2"}],
      "installed games from every Steam library, Proton left out")
main.shared_write("ls-deck", "Decky LS", {"1237970": {"frame_generation": True, "limit": 30, "output": 60}})
check(run(p.game_check("1237970"))["frame_generation_by"] == "Decky LS", "game check: another plugin limits the game")
check(run(p.game_check("1237950")) == {"anti_cheat": False, "anti_cheat_allowed": False, "frame_generation_by": ""},
      "game check: free game")
main.shared_remove("ls-deck")

# from 1.0.x (global settings): games with the launch option keep the global values as their own
saved = open(main.SETTINGS_FILE).read()
with open(main.SETTINGS_FILE, "w") as fh:
    json.dump({"global": {"enabled": True, "fps": 45, "method": "late"},
               "games": {"10": {"enabled": False, "fps": 50, "method": "early", "name": "Own"}},
               "attached": {"10": "Own", "20": "Global"}}, fh)
old = main.Store(None)
old.load()
check(old.data["games"]["20"] == {"enabled": True, "fps": 45, "method": "late", "name": "Global", "own": True}
      and old.data["games"]["10"]["fps"] == 50 and "global" not in old.data and old.data["version"] == 2,
      "1.0.x settings: a game on the global settings keeps them as its own, own profiles stay")
with open(main.SETTINGS_FILE, "w") as fh:
    fh.write(saved)

# default profile: copied by a game when it starts, its own from then on
run(p.set_default_profile(50, "late"))
run(p.set_game("77", "New", True, 50, "late", False))
run(p.attached("77", "New", True))
run(p.set_default_profile(45, "early"))
g = run(p.get_game("77"))
check(g["fps"] == 45 and g["method"] == "early" and not g["own"], "not started yet: follows the default profile")
real_procs, real_started = main.game_processes, main.started_with
main.game_processes = lambda appid: [1] if appid == "77" else []
main.started_with = lambda pids, marker=b"": bool(pids)
run(p.set_default_profile(30, "late"))
g = run(p.get_game("77"))
check(g["fps"] == 45 and g["own"], "started: its own profile, the default profile no longer changes it")
run(p.delete_game("77"))
g = run(p.get_game("77"))
check(not g["profile"] and not g["enabled"] and not g["attached"] and "fps_limit=0\n" in conf("77"),
      "deleted while it runs: off, no limit at once")
main.game_processes, main.started_with = real_procs, real_started
run(p.set_default_profile(None, "early"))
check(run(p.get_default_profile()) == {"fps": None, "method": "early"}, "default profile reset")

run(p._unload())
check("fps_limit=0\n" in conf("570"), "plugin stops: no game is limited")
run(p.attached("570", "Dota 2", False))
check(not os.path.exists(main.conf_path("570")), "removed from a game: its file is deleted")
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
