# Decky Mango Limiter

A frame rate limiter for the Steam Deck that uses **MangoHud's own limiter**:

- **Early** waits right before a frame is shown: the flattest frame times (like RTSS' *front edge sync*).
- **Late** waits right after it: the lowest input latency.

Laid out like Steam's Performance menu: **Limit frame rate** (global, for every game), the frame rate,
the method, and **Use per-game profile** while a game runs. Changes apply while the game runs.

## How it works

The plugin adds one part to a game's launch options when the game starts with the limit on:

```
MANGOHUD=1 MANGOHUD_CONFIGFILE=~/.config/decky-mango-limiter/<appid>.conf %command%
```

MangoHud's Vulkan layer then loads into the game (from the game's next start) and reads that file:
`fps_limit`, `fps_limit_method` (early/late) and `no_display`, so Steam's own performance overlay stays
as it is. MangoHud watches the file and re-reads it when it changes: the plugin rewrites it whenever you
change a setting, so no restart is needed after the first one.

MangoHud is **not** bundled: the plugin uses the MangoHud Vulkan layer installed on the system and says
so when none is found. Vulkan games (and Proton games through DXVK / VKD3D-Proton) get MangoHud's
Vulkan layer. Games that draw with OpenGL are found automatically on their first start with the limit
and from then on start through MangoHud's own `mangohud` command (one more restart); a game it still
cannot join is shown as such.

## Turn off other limiters

Steam's own frame limit counts against this one. With **Set Steam's refresh rate** on (the default),
the plugin does it for you while a game is limited: it turns on **Disable Frame Limit** in Steam's
Performance menu and sets the highest refresh rate your frame rate fits (e.g. 60 Hz for 30 FPS, 40 Hz
for 40 FPS), in the profile Steam uses for the game. It keeps them while the game is limited (turned on
or changed in Steam, they are set again) and puts Steam's settings back when the game ends. External displays are left alone; there, and with the switch off, the plugin names the rates
that fit. The frame rate slider only offers frame rates that fit the screen's refresh rates, like
Steam's (on the LCD Deck no 31-39 FPS). With VRR on in Steam (external displays that support it) any
frame rate is allowed and only Steam's frame limit is turned off. Turn off the game's own limit as well.

## Works with the other lumen-tools plugins

Decky Mango Limiter, Steadyframe Limiter, Decky Smooth Frames, LS Deck and DeckGlass tell each other what
they do in which game (`~/.local/share/lumen-tools/deck`). Where Smooth Frames or LS Deck generate
frames, they limit the real frames themselves and the Mango Limiter steps back (`fps_limit=0`) in that
game; where the Mango Limiter limits, Steadyframe steps back.

## Anti-cheat

Games with anti-cheat files in their folder (EasyAntiCheat, BattlEye, …) are left untouched: MangoHud
runs inside the game. **Limit anyway (at your own risk)** allows one game; the choice is shared with the
other lumen-tools plugins, and **Ignore all anti-cheat games again** takes every allowance back.

## Uninstalling

Press **Remove from all games** first: it takes the part out of every game's launch options. While the
plugin is not running, the files say `fps_limit=0`, so games are never limited without it.

## Credits

- [MangoHud](https://github.com/flightlessmango/MangoHud) (MIT) does the limiting; it is used as
  installed on the system, not bundled. Not affiliated with MangoHud or Valve.
- Plugin framework: [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) and its plugin
  template (BSD-3-Clause).

## License

BSD-3-Clause, see [LICENSE](LICENSE).
