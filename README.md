# Decky Mango Limiter

A frame rate limiter for SteamOS devices (Steam Deck, Legion Go S, Steam Machine …) that uses **MangoHud's own limiter**:

- **Early** waits right before a frame is shown: the flattest frame times (like RTSS' *front edge sync*).
- **Late** waits right after it: the lowest input latency.

Simple like Steam's Performance menu: in a running game, **Limit frame rate**, the frame rate and the
method. Each game is on or off by itself and keeps its own frame rate and method. Changes apply while
the game runs.

## How it works

The plugin adds one part to a game's launch options when you turn the limit on for it:

```
MANGOHUD=1 MANGOHUD_CONFIGFILE=~/.config/decky-mango-limiter/<appid>.conf %command%
```

MangoHud's Vulkan layer then loads into the game (from the game's next start) and reads that file:
`fps_limit`, `fps_limit_method` (early/late) and `no_display`, so Steam's own performance overlay stays
as it is. MangoHud watches the file and re-reads it when it changes: the plugin rewrites it whenever you
change a setting, so no restart is needed after the first one.

Turning **Limit frame rate** off in a running game ends the limit at once and takes the launch option
out right away, as Decky LS and Decky Smooth Frames do. MangoHud stays in the game until it ends, so
turning the limit on again in the same session works at once too (an easy A/B comparison).

To skip even that first restart, turn games on before they start: **Manually activate for game** opens
a list of the installed games (Steam and non-Steam, the most recently played first, with a search),
with **Turn on all** and **Turn off all**. A game switched on there gets the launch option right away;
switched off, its limit is turned off and the launch option taken out.

A game turned on for the first time starts with your default profile: until you change that, at the highest refresh rate of the display that shows the game (60 on the
LCD Deck, 90 on the OLED Deck, e.g. 120 on other handhelds or a TV) with Early, like Steam's own frame limit: nothing changes
until you lower the frame rate in the running game. So *Turn on all* only prepares every game. OpenGL
games are only found at their first start, so they still need one restart.

MangoHud is **not** bundled: the plugin uses the MangoHud Vulkan layer installed on the system and says
so when none is found. Vulkan games (and Proton games through DXVK / VKD3D-Proton) get MangoHud's
Vulkan layer. Games that draw with OpenGL are found automatically on their first start with the limit
and start through MangoHud's own `mangohud` command from their next start; a game it still cannot
join is shown as such.

## Turn off other limiters

Steam's own frame limit counts against this one. While a game is limited, the plugin turns it off for you: it
turns on **Disable Frame Limit** in Steam's Performance menu. With **Set Steam's refresh rate** on (the
default), it also sets the refresh rate equal to your frame rate if the screen can run at it, else the
highest one your frame rate fits (e.g. 40 Hz for 40 FPS, 60 Hz for 30 FPS). It does this only in the game's own Steam profile: it turns on **Use per-game profile**
for the game and waits until Steam has loaded that profile (a few seconds after the start), so Steam's
global profile is never changed. It keeps them while the game is limited (turned on or changed in
Steam, they are set again). When the game ends, Steam goes back to its global profile by itself; when
the game runs without the limit, Steam's own frame limit is turned back on in its profile, at the
screen's highest rate. External displays are left alone (unless VRR is on, see below); there the plugin names the rates
that fit. With **Set Steam's refresh rate** off, Steam's frame limit still stays off, only the refresh rate is yours to set. The frame rate slider only offers frame rates that fit the screen's refresh rates, like
Steam's (on the LCD Deck no 31-39 FPS). With VRR on in Steam, any
frame rate is allowed: Steam's frame limit is turned off, a built-in screen stays at its highest refresh rate, and
**Set Steam's refresh rate** is greyed out, as the screen follows the frame rate by itself. Turn off the game's own limit as well.

## Default profile and game profiles

While no game runs, the panel shows the **default profile**. A game without its own profile takes a copy of it when it
starts, and from then on that copy is the game's own profile: changes made in the game stay there, and later changes to the
default profile do not touch it. It holds the
frame rate and the method; until you change it, that is the screen's highest refresh rate with Early.

- **Turning a game off** keeps its profile.
- **Delete game profile** (in the running game, or in the list under *Manually activate for game*) deletes one game's
  settings and launch option and turns the limiter off for it, at once also in a running game. Turned on again,
  the game starts from the default profile.
- **Delete all game profiles** does this for every game. The default profile stays; *Reset default profile* sets it back.

## Works with the other lumen-tools plugins

Decky Mango Limiter, Decky Smooth Frames, Decky LS and Decky Glass tell each other what they do in which
game (`~/.local/share/lumen-tools/deck`). Where Decky Smooth Frames or Decky LS generate frames, they limit
the real frames themselves and the Mango Limiter steps back (`fps_limit=0`) in that game.

## Flatpak apps (e.g. RetroDECK)

Games that run inside a Flatpak app (RetroDECK, Heroic, …) only get MangoHud from Flathub's MangoHud extension, one
version per Flatpak runtime (24.08, 25.08, …), and Flatpak does not install it with the apps. The plugin takes care
of it automatically: when it starts, it installs or updates MangoHud for every runtime version your Flatpak apps use and
removes versions nothing uses any more. If no Flatpak app needs MangoHud, the newest version stays installed
for apps installed later and the others are removed. All of this happens in your own Flatpak installation (`--user`), which the plugin may change without a password; Flatpak apps installed system-wide use it too. MangoHud versions installed system-wide are left as they are. Nothing else is touched. **Check now** (in the panel, under *MangoHud for Flatpak
apps*) does the same at once and shows below what it did. Decky Mango Limiter, Decky LS and Decky Smooth Frames all do
this; one check is enough for all of them.

By hand, in the desktop mode's terminal:

```
need=$(flatpak list --runtime --columns=application,branch | awk '$1=="org.freedesktop.Platform.GL.default"{sub(/-?extra$/,"",$2); print $2}' | sort -u)
have=$(flatpak list --user --runtime --columns=application,branch | awk '$1=="org.freedesktop.Platform.VulkanLayer.MangoHud"{print $2}' | sort -u)
flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
for v in $need; do flatpak remote-info --user flathub org.freedesktop.Platform.VulkanLayer.MangoHud//$v >/dev/null 2>&1 && flatpak install --user -y --or-update flathub org.freedesktop.Platform.VulkanLayer.MangoHud//$v; done
for v in $have; do echo "$need" | grep -qx "$v" || flatpak uninstall --user -y org.freedesktop.Platform.VulkanLayer.MangoHud//$v; done
```

## Anti-cheat

Games with anti-cheat files in their folder (EasyAntiCheat, BattlEye, …) are left untouched: MangoHud
runs inside the game. **Limit anyway (at your own risk)** allows one game; the choice is shared with the
other lumen-tools plugins, and **Ignore all anti-cheat games again** takes every allowance back.

## Uninstalling

Press **Delete all game profiles** first: it takes the part out of every game's launch options. While the
plugin is not running, the files say `fps_limit=0`, so games are never limited without it.

## Credits

- [MangoHud](https://github.com/flightlessmango/MangoHud) (MIT) does the limiting; it is used as
  installed on the system, not bundled. Not affiliated with MangoHud or Valve.
- Plugin framework: [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) and its plugin
  template (BSD-3-Clause).
- How the list of installed games for *Manually activate for game* is found is adapted from
  [Decky LSFG-VK](https://github.com/xXJSONDeruloXx/decky-lsfg-vk) by Kurt Himebauch (BSD-3-Clause,
  Copyright (c) 2025, Kurt Himebauch; licence text in `licenses/decky-lsfg-vk-LICENSE.txt`).

## License

BSD-3-Clause, see [LICENSE](LICENSE).
