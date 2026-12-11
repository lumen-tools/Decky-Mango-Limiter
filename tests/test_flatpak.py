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

# the stand-in: state.json = {"runtimes": [[app, branch]], "remote": [branches], "offline": bool}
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
if a[0] == "list":
    for app, br in st["runtimes"]:
        print(app + "\\t" + br)
elif a[0] == "remote-ls":
    if st.get("offline"):
        print("error: Unable to load summary from remote flathub: Could not resolve hostname", file=sys.stderr); sys.exit(1)
    print("org.freedesktop.Platform\\t25.08")
    for br in st["remote"]:
        print(M + "\\t" + br)
elif a[0] == "remote-info":
    if st.get("offline"):
        print("error: Unable to load summary from remote flathub: Could not resolve hostname", file=sys.stderr); sys.exit(1)
    br = a[-1].split("//")[1]
    sys.exit(0 if br in st["remote"] else 1)
elif a[0] == "install":
    br = a[-1].split("//")[1]
    if [M, br] not in st["runtimes"]:
        st["runtimes"].append([M, br])
    st.setdefault("commits", {{}})[br] = st.get("newcommit", {{}}).get(br, "c1")
    save()
elif a[0] == "info":
    print(st.get("commits", {{}}).get(a[-1].split("//")[1], "c1"))
elif a[0] == "uninstall":
    br = a[-1].split("//")[1]
    st["runtimes"] = [r for r in st["runtimes"] if r != [M, br]]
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
def setup(**st):
    json.dump(st, open(state, "w"))
def installed():
    return sorted(b for a, b in json.load(open(state))["runtimes"] if a == M)

# like the owner's Deck: graphics 25.08 and 25.08-extra, MangoHud 25.08 installed
setup(runtimes=[["org.freedesktop.Platform.GL.default", "25.08"], ["org.freedesktop.Platform.GL.default", "25.08-extra"],
                [M, "25.08"]], remote=["24.08", "25.08", "26.08"], commits={"25.08": "c1"})
r = main.flatpak_mangohud_check(force=True)
check(r["state"] == "ok" and "All versions fit" in r["text"] and installed() == ["25.08"], f"all fit: {r['text']}")

# RetroDECK moved to 26.08: 26.08 installed, 25.08 no longer used and removed, an update reported
setup(runtimes=[["org.freedesktop.Platform.GL.default", "26.08"], [M, "25.08"], [M, "24.08"]], remote=["24.08", "25.08", "26.08"])
r = main.flatpak_mangohud_check(force=True)
check(installed() == ["26.08"] and "Installed MangoHud 26.08" in r["text"] and "Removed MangoHud 24.08, 25.08" in r["text"],
      f"new runtime: {r['text']}")

# an update within a version
setup(runtimes=[["org.freedesktop.Platform.GL.default", "26.08"], [M, "26.08"]], remote=["26.08"],
      commits={"26.08": "old"}, newcommit={"26.08": "new"})
r = main.flatpak_mangohud_check(force=True)
check(r["state"] == "changed" and "Updated MangoHud 26.08" in r["text"], f"update: {r['text']}")

# Flathub has none for an old version; offline
setup(runtimes=[["org.freedesktop.Platform.GL.default", "20.08"]], remote=["25.08"])
r = main.flatpak_mangohud_check(force=True)
check("no MangoHud for 20.08" in r["text"] and installed() == [], f"none on Flathub: {r['text']}")
setup(runtimes=[["org.freedesktop.Platform.GL.default", "25.08"]], remote=["25.08"], offline=True)
r = main.flatpak_mangohud_check(force=True)
check(r["state"] == "offline" and installed() == [], f"offline: {r['text']}")

# no Flatpak app needs it: the newest version on Flathub is installed, the others removed
setup(runtimes=[[M, "24.08"]], remote=["24.08", "25.08", "26.08"])
r = main.flatpak_mangohud_check(force=True)
check(installed() == ["26.08"] and "newest version is kept ready" in r["text"] and "Removed MangoHud 24.08" in r["text"],
      f"no Flatpak apps: {r['text']}")
setup(runtimes=[[M, "26.08"]], remote=["25.08", "26.08"], commits={"26.08": "c1"})
r = main.flatpak_mangohud_check(force=True)
check(installed() == ["26.08"] and "All versions fit" in r["text"], f"no Flatpak apps, newest there: {r['text']}")
setup(runtimes=[[M, "24.08"]], remote=["26.08"], offline=True)
r = main.flatpak_mangohud_check(force=True)
check(installed() == ["24.08"] and r["state"] == "offline", f"no Flatpak apps, offline: nothing removed: {r['text']}")

# automatic: skipped when checked recently (by any plugin), runs again later
setup(runtimes=[["org.freedesktop.Platform.GL.default", "25.08"]], remote=["25.08"])
main.flatpak_mangohud_check()
check(installed() == [], "automatic: not repeated right after a check")
d = main.flatpak_mangohud_load(); d["time"] = 0; main._flatpak_mangohud_save(d)
main.flatpak_mangohud_check()
check(installed() == ["25.08"], "automatic: runs when the last check is older")

# "Check now" (the button) always runs
import asyncio
setup(runtimes=[["org.freedesktop.Platform.GL.default", "26.08"], [M, "25.08"]], remote=["25.08", "26.08"])
r = asyncio.run(main.Plugin().check_mangohud_flatpak())
check(installed() == ["26.08"] and "Installed MangoHud 26.08" in r["text"] and r["time"] > 0, f"check now: {r['text']}")

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
