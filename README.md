# Go Touch Grass

Gentle break reminders for handheld gaming on SteamOS (Decky Loader plugin).

- **Break reminder** every 45 min (15–60) for a real break of 4 min (1–15): stand up, stretch, drink water.
  If you keep playing: no repeat, one more reminder after 10 min (default), or every 10 min until a break.
  Ignoring a reminder doesn't push the next ones back: 45 → 55 → 90 → 100 min (snoozing does).
- **Eye break**: look at something far away for 20 seconds. *Sometimes* (default: about every other
  break period, at a random moment), *regularly* (every 10–30 min) or off. Never within 10 min before
  or after a break reminder.
- **Breaks are detected automatically**: when Steam's screensaver starts (it starts after a set time
  without any input) or the device sleeps, and you were away at least the break length. The next
  reminder then counts from when you're back. Apps that keep the screen awake (video players) keep the
  screensaver from starting, so watching a video doesn't count as a break.
- Sound on/off per reminder type (the plugin makes Steam honour "no sound" for its toasts, which
  Steam otherwise ignores for Decky toasts), snooze for 15 min.

- **Break screen**: a full-screen countdown with one random tip (eyes, neck, hands, moving, water). It opens
  when you press the Steam button while a break is due, when you quit the game, right away when no game
  is running, or with "Start break now" in the panel — never in the middle of a game and never from the
  "…" menu. Hold any button (or touch the screen) for 5 seconds to end it early; that doesn't count as a
  break, and a short toast tells you when the next reminder comes. After the countdown, the next press
  counts the break and takes you back to your game.
  *Quiet during the break* (on by default) mutes the game and every other app while the break screen is
  open — music otherwise plays on under it — and gives the sound back when you leave; the "break over"
  sound still plays. A game that is quit while muted is not left muted the next time it starts.
  Backgrounds: Night, Sunset, Forest, Ocean, the current game's art, or an image of your own.
- **Travel tips**: in a seat on a plane, train, bus or car the break screen leaves out tips that need a
  room, going outside or space around you (no "walk to another room", no big arm stretches); what's left
  works in a seat — ankle circles, calf pumps, a seated twist, neck and hands, looking out the window — plus
  a short walk "if you can". *Automatic* (default) turns them on in airplane mode (a switch: turn it off if
  you use airplane mode at home) or on a network you marked as a travel network (e.g. your phone's hotspot);
  or *Always* / *Off*. The network name is read from NetworkManager when needed and only stored if you mark
  it.
- **Per game**: turn the break screen off for a game (e.g. a competitive one) — then you only get the
  reminders while playing it; quitting it still opens the break screen.
- **"Why?"** buttons explain each kind of break in a few sentences, with the study behind it.

Tested on a Lenovo Legion Go S with SteamOS 3.9.5. It relies on Steam internals (the screensaver page in
Steam's CEF list, Steam's settings and menu stores — the Steam button opens the break screen through the
menu store's OpenSideMenu — and NavigateToRunningApp), which a Steam update could change.

## Development

    pnpm install && pnpm run build     # frontend → dist/index.js
    python3 -I tests/test_main.py      # backend tests (simulated clocks, no device needed)
