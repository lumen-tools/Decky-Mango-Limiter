"""Tests "MangoHud for Flatpak apps" (lumen-tools mangohud flatpak block) with a stand-in for the
flatpak command. usage: python3 tests/test_flatpak.py"""
import importlib.util
import json
import os
import stat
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

# the stand-in: state.json = {"runtimes": [[app, branch, installation]], "remote": [branches],
# "offline": bool, "user_remotes": [names]}; the plugin may only change the user's installation
bindir = tempfile.mkdtemp()
state = os.path.join(bindir, "state.json")
script = os.path.join(bindir, "flatpak")
with open(script, "w") as fh:
    fh.write(f'''#!{sys.executable}
import json, sys
S = {state!r}
st = json.load(open(S))
a = sys.argv[1:]
M = "org.freedesktop.Platform.VulkanLayer.MangoHud"
def save(): json.dump(st, open(S, "w"))
def offline():
    if st.get("offline"):
        print("error: Unable to load summary from remote flathub: Could not resolve hostname", file=sys.stderr); sys.exit(1)
user = "--user" in a
args = [x for x in a if not x.startswith("-")]
if any(x not in ("--user", "-y", "--noninteractive", "--or-update", "--runtime", "--if-not-exists", "--show-commit")
       and not x.startswith("--columns=") for x in a if x.startswith("-")):
    print("unexpected option", a, file=sys.stderr); sys.exit(2)
if args[0] in ("install", "uninstall", "remote-add") and not user:
    print("error: Flatpak system operation Deploy not allowed for user", file=sys.stderr); sys.exit(1)
if args[0] == "list":
    for app, br, inst in st["runtimes"]:
        print(app + "\\t" + br + "\\t" + inst)
elif args[0] == "remotes":
    print("\\n".join(st.get("user_remotes", ["flathub"])))
elif args[0] == "remote-add":
    offline()
    st.setdefault("user_remotes", []).append(args[1]); save()
elif args[0] in ("remote-ls", "remote-info"):
    if user and "flathub" not in st.get("user_remotes", ["flathub"]):
        print("error: Remote \'flathub\' not found", file=sys.stderr); sys.exit(1)
    offline()
    if args[0] == "remote-ls":
        print("org.freedesktop.Platform\\t25.08")
        for br in st["remote"]:
            print(M + "\\t" + br)
    else:
        sys.exit(0 if args[-1].split("//")[1] in st["remote"] else 1)
elif args[0] == "install":
    br = args[-1].split("//")[1]
    if [M, br, "user"] not in st["runtimes"]:
        st["runtimes"].append([M, br, "user"])
    st.setdefault("commits", {{}})[br] = st.get("newcommit", {{}}).get(br, "c1")
    save()
elif args[0] == "info":
    print(st.get("commits", {{}}).get(args[-1].split("//")[1], "c1"))
elif args[0] == "uninstall":
    br = args[-1].split("//")[1]
    st["runtimes"] = [r for r in st["runtimes"] if r != [M, br, "user"]]
    save()
''')
os.chmod(script, os.stat(script).st_mode | stat.S_IEXEC)
os.environ["PATH"] = bindir + os.pathsep + os.environ["PATH"]

ok = True
def check(cond, text):
    global ok
    print(("PASS " if cond else "FAIL ") + text)
    ok = ok and bool(cond)

M = "org.freedesktop.Platform.VulkanLayer.MangoHud"
GL = "org.freedesktop.Platform.GL.default"
def setup(**st):
    json.dump(st, open(state, "w"))
def installed(inst="user"):
    return sorted(b for a, b, i in json.load(open(state))["runtimes"] if a == M and i == inst)
def remotes():
    return json.load(open(state)).get("user_remotes", ["flathub"])

# like the owner's Deck: graphics 25.08 and 25.08-extra and MangoHud 25.08, all system-wide; the user's
# installation knows no Flathub yet. Flathub is added for the user and MangoHud 25.08 installed there;
# the system-wide one stays untouched (a system-wide change would need a password)
setup(runtimes=[[GL, "25.08", "system"], [GL, "25.08-extra", "system"], [M, "25.08", "system"]],
      remote=["24.08", "25.08", "26.08"], user_remotes=[])
r = main.flatpak_mangohud_check(force=True)
check(r["state"] == "changed" and "Installed MangoHud 25.08" in r["text"] and installed() == ["25.08"]
      and installed("system") == ["25.08"] and remotes() == ["flathub"], f"owner's Deck: {r['text']}")
r = main.flatpak_mangohud_check(force=True)
check(r["state"] == "ok" and "All versions fit" in r["text"], f"then all fit: {r['text']}")

# RetroDECK moved to 26.08: 26.08 installed, the user's 24.08 and 25.08 removed, system-wide 25.08 kept
setup(runtimes=[[GL, "26.08", "system"], [M, "25.08", "user"], [M, "24.08", "user"], [M, "25.08", "system"]],
      remote=["24.08", "25.08", "26.08"])
r = main.flatpak_mangohud_check(force=True)
check(installed() == ["26.08"] and installed("system") == ["25.08"] and "Installed MangoHud 26.08" in r["text"]
      and "Removed MangoHud 24.08, 25.08" in r["text"] and r["state"] == "changed", f"new runtime: {r['text']}")

# apps in the user's installation count too
setup(runtimes=[[GL, "24.08", "user"]], remote=["24.08", "25.08"])
r = main.flatpak_mangohud_check(force=True)
check(installed() == ["24.08"], f"user's apps: {r['text']}")

# an update within a version
setup(runtimes=[[GL, "26.08", "system"], [M, "26.08", "user"]], remote=["26.08"],
      commits={"26.08": "old"}, newcommit={"26.08": "new"})
r = main.flatpak_mangohud_check(force=True)
check(r["state"] == "changed" and "Updated MangoHud 26.08" in r["text"], f"update: {r['text']}")

# Flathub has none for an old version; offline (also when Flathub still has to be added for the user)
setup(runtimes=[[GL, "20.08", "system"]], remote=["25.08"])
r = main.flatpak_mangohud_check(force=True)
check("no MangoHud for 20.08" in r["text"] and installed() == [], f"none on Flathub: {r['text']}")
setup(runtimes=[[GL, "25.08", "system"]], remote=["25.08"], offline=True)
r = main.flatpak_mangohud_check(force=True)
check(r["state"] == "offline" and installed() == [], f"offline: {r['text']}")
setup(runtimes=[[GL, "25.08", "system"]], remote=["25.08"], offline=True, user_remotes=[])
r = main.flatpak_mangohud_check(force=True)
check(r["state"] == "offline" and installed() == [] and "nothing changed" in r["text"], f"offline, no Flathub yet: {r['text']}")

# no Flatpak app needs it: the newest version on Flathub is installed, the user's others removed
setup(runtimes=[[M, "24.08", "user"], [M, "24.08", "system"]], remote=["24.08", "25.08", "26.08"])
r = main.flatpak_mangohud_check(force=True)
check(installed() == ["26.08"] and installed("system") == ["24.08"] and "newest version is kept ready" in r["text"]
      and "Removed MangoHud 24.08" in r["text"], f"no Flatpak apps: {r['text']}")
setup(runtimes=[[M, "26.08", "user"]], remote=["25.08", "26.08"], commits={"26.08": "c1"})
r = main.flatpak_mangohud_check(force=True)
check(installed() == ["26.08"] and "All versions fit" in r["text"], f"no Flatpak apps, newest there: {r['text']}")
setup(runtimes=[[M, "24.08", "user"]], remote=["26.08"], offline=True)
r = main.flatpak_mangohud_check(force=True)
check(installed() == ["24.08"] and r["state"] == "offline", f"no Flatpak apps, offline: nothing removed: {r['text']}")

# automatic: skipped when checked recently (by any plugin), runs again later
setup(runtimes=[[GL, "25.08", "system"]], remote=["25.08"])
main.flatpak_mangohud_check()
check(installed() == [], "automatic: not repeated right after a check")
d = main.flatpak_mangohud_load(); d["time"] = 0; main._flatpak_mangohud_save(d)
main.flatpak_mangohud_check()
check(installed() == ["25.08"], "automatic: runs when the last check is older")

# "Check now" (the button) always runs
import asyncio
setup(runtimes=[[GL, "26.08", "system"], [M, "25.08", "user"]], remote=["25.08", "26.08"])
r = asyncio.run(main.Plugin().check_mangohud_flatpak())
check(installed() == ["26.08"] and "Installed MangoHud 26.08" in r["text"] and r["time"] > 0, f"check now: {r['text']}")

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
