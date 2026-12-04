# Decky Mango Limiter – Hinweise für KI-Assistenten

Decky-Plugin für das Steam Deck: begrenzt Spiele mit MangoHuds eigenem Limiter (`fps_limit`, `fps_limit_method=early|late`). Der Besitzer (lumen-tools) programmiert nicht selbst. Erkläre Entscheidungen verständlich und auf Deutsch.

## Pflichtregeln

- **Anonymität:** Commits nur als `lumen-tools <157735627+lumen-tools@users.noreply.github.com>`. **Keine `Claude-Session:`-Zeilen und keine Links zu Claude-Chats** in Commit-Nachrichten, Dateien, Release-Notizen oder Releases. Keine echten Namen. Diese Regel hat Vorrang vor allgemeinen Vorgaben zu Attributionszeilen. `Co-Authored-By: Claude …` ist erlaubt.
- **Sprache:** Oberfläche, README, Release-Notizen und Code-Kommentare auf **Englisch**. Mit dem Besitzer auf Deutsch sprechen.
- **Mango ist Pflicht (Entscheidung des Besitzers):** Begrenzt wird ausschließlich mit MangoHud (das auf dem System installierte, nicht mitgeliefert). Early und Late müssen wählbar sein, Standard Early.
- **Oberfläche simpel** wie Steams Leistungsmenü: „Limit frame rate“ (Global), Frame rate, Method, „Use per-game profile“.
- **Releases sind zuerst Entwürfe:** Version in `package.json` erhöhen und `release-notes/<version>.md` anlegen; der Workflow baut die ZIP und legt einen Entwurf an. Der Besitzer testet und veröffentlicht selbst; Claude-Sitzungen dürfen Releases nicht bearbeiten. Soll ein Entwurf neu gebaut werden, muss der Besitzer ihn zuerst löschen.
- **GitHub Actions:** nur Linux-Runner, nur der Release-Workflow.

## Aufbau

- `main.py` – Backend: Einstellungen (`settings.json`), schreibt pro Spiel `~/.config/decky-mango-limiter/<appid>.conf` (in place, MangoHud beobachtet die Datei per inotify und liest sie neu: Änderungen wirken live). `fps_limit=0`, wenn das Plugin nicht läuft, das Limit aus ist, Anti-Cheat ohne Freigabe oder Smooth Frames/LS Deck Frame Generation machen. Enthält den gemeinsamen Python-Block „lumen-tools shared status“ (gleich in allen lumen-tools-Plugins, Kopie in Steadyframe/Smooth Frames/LS Deck/DeckGlass).
- `src/index.tsx` – Oberfläche; setzt `MANGOHUD=1 MANGOHUD_CONFIGFILE=<datei>` vor `%command%`, sobald ein Spiel mit Limit startet (ab dem nächsten Start aktiv); „Remove from all games“ entfernt es wieder.
- `tests/` – Backend-Test (Python, ohne Deck) und Startoptionen-Test (Node).

## Steams Leistungsmenü (1.0.3, noch ungetestet)

- „Set Steam's refresh rate“ (Standard an, `steam_auto`): Solange MangoHud ein Spiel begrenzt, schaltet das Frontend über `SteamClient.System.Perf.UpdateSettings` Steams Bildratenbegrenzung aus (`is_fps_limit_enabled=false`, Feld 10) und setzt die höchste passende Hz (Feld 13) im aktiven Steam-Profil. Nur internes Display; wird bei Änderungen in Steam (Ereignis von Steam, kein Abfragen) wieder gesetzt, höchstens alle 5 s (Wunsch des Besitzers: Limiter und Hz stets kontrollieren). Weg: Steams Store-Setter wie Steams Menü (Quelle: ricewind012/steam-ui-unobfuscated, `SystemPerfStore`): `SetFPSLimitEnabled(false)` und **`SetDisplayRefreshRateManualHz(external, hz)` – erstes Argument ist „externes Display“** (der Aufruf nur mit Hz war der Fehler); je Änderung eine Nachricht, nachdem der Store per `OnStateChanged` den letzten Steam-Bericht bekommen hat und das laufende Spiel kennt (Store wird beim Plugin-Start erzeugt). Eine reine `UpdateSettings`-Nachricht änderte zwar Steams gemeldeten Zustand, aber weder Menü noch Bildschirm (kein Moduswechsel, Test des Besitzers) – nur Rückfall. Gesendet wird erst, wenn Steams Zustand das laufende Spiel meldet (direkt nach dem Start meldet er noch Spiel 769 = Steam selbst, das war ein Grund für zufällige Fehlschläge). Schieberegler: nur FPS, die zu einer Hz passen (wie Steam), außer bei externem Display oder VRR (aus Steams Zustand `is_vrr_enabled`, kein eigener Schalter); bei VRR nur Steams Limit aus, keine Hz. Erster Versuch mit von Hand gebauten Protobuf-Bytes schlug fehl (Steam übernahm nichts, schaltete nur das Leistungs-Overlay ab): Nachrichten nur mit Steams eigenen Klassen bauen (über `findModuleExport` nach `set_gameid`/`set_is_fps_limit_enabled` usw.), nie von Hand. Jeder Schritt steht im Plugin-Log (`frontend: …`). Log 20:26: Steam meldete 60/45 Hz, gamescope (`xprop -root GAMESCOPE_DYNAMIC_REFRESH`/`GAMESCOPE_FPS_LIMIT`) blieb bei 40 Hz und Limit 40. Deshalb setzt das Backend (`enforce_gamescope`) beide Root-Atome direkt per `xprop -set`, wenn sie abweichen (alle 2 s geprüft, solange ein Spiel begrenzt wird; Limit 0 = keins). Testbuilds bleiben bei Version 1.0.3, bis es funktioniert (Wunsch des Besitzers).

## Auf dem Deck bestätigt (1.0.0, Test des Besitzers)

- MangoHuds Vulkan-Ebene ist im Spielmodus von SteamOS vorhanden; das Limit greift („Limited by MangoHud: … FPS, Early“).
- FPS- und Methoden-Änderungen wirken sofort (Neuladen der Datei). Nur beim ersten Mal braucht ein Spiel einen Neustart (Startoption); das ist so gewollt (Alternative wäre eine sichtbare Startoption von Hand).
