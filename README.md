# Go Touch Grass

Gentle break reminders for handheld gaming on SteamOS (Decky Loader plugin).

- **Break reminder** every 45 min (15–60) for a real break of 4 min (1–15): stand up, stretch, drink water.
  If you keep playing: no repeat, one more reminder after 10 min (default), or every 10 min until a break.
- **Eye break**: look at something far away for 20 seconds. *Sometimes* (default: about every other
  break period, at a random moment), *regularly* (every 10–30 min) or off. Never within 10 min before
  or after a break reminder.
- **Breaks are detected automatically**: when Steam's screensaver starts (it starts after a set time
  without any input) or the device sleeps, and you were away at least the break length. The next
  reminder then counts from when you're back. Apps that keep the screen awake (video players) keep the
  screensaver from starting, so watching a video doesn't count as a break.
- Sound on/off per reminder type (the plugin makes Steam honour "no sound" for its toasts, which
  Steam otherwise ignores for Decky toasts), snooze for 15 min.

Planned: a full-screen break screen when you press the Steam button while a break is due (never in the
middle of a game), per-game exceptions, and short "why" notes with sources.

Tested on a Lenovo Legion Go S with SteamOS 3.9.5. It relies on Steam internals (the screensaver page in
Steam's CEF list, Steam's settings store), which a Steam update could change.

## Development

    pnpm install && pnpm run build     # frontend → dist/index.js
    python3 -I tests/test_main.py      # backend tests (simulated clocks, no device needed)
