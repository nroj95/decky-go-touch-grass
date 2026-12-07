"""
main.py — backend of the Decky plugin "Go Touch Grass" (break reminders, SteamOS Game Mode).

What it does
  Two reminders, shown by the frontend as Steam toasts:
  - Break: every `interval_min` (default 45) of play, a reminder to take a real break of
    `break_min` (default 4) minutes. The "repeat" setting decides what happens when it is ignored:
    "off" = next reminder after a full interval, "once" (default) = one follow-up after
    FOLLOW_UP_MIN, then a full interval, "until_break" = a follow-up every FOLLOW_UP_MIN.
    The rounds keep their rhythm: the next round counts from the ignored round's first reminder, not
    from its follow-up (45 → 55 → 90 → 100, not 45 → 55 → 100), so ignoring a reminder never pushes
    the later ones back; it comes at least FOLLOW_UP_MIN after the follow-up. Snoozing does push it.
  - Eye break, "look at something far away for 20 seconds". `eye_mode`:
    "sometimes" (default): about every other reminder period (SOMETIMES_CHANCE) gets one eye break,
      at a random moment between EYE_QUIET_START_MIN after the period began and EYE_QUIET_MIN
      before the break reminder — light enough not to feel like spam;
    "regular": every `eye_interval_min` (10–30, default 20);
    "off".
    Never within EYE_QUIET_MIN before or after a break reminder, so two never come close together.
    A reminder period starts with a fresh cycle (after a break) or with a break reminder that
    schedules the next one a full interval later.

How breaks are detected (all verified on a Legion Go S, SteamOS 3.9.5)
  - Steam's screensaver: Steam creates a CEF page titled "Steam Screensaver" only while it runs, so
    polling Steam's CEF debugger list (127.0.0.1:8080/json, the port Decky itself uses) tells when it
    starts and ends. It starts after the screensaver delay of no input (Steam's own idle logic, which
    sees all input incl. in-game controls), so the last touch was `delay` seconds before it started.
    Apps that keep the screen awake (video players) keep it from starting: watching is not a break.
  - Sleep: CLOCK_MONOTONIC stops during suspend, CLOCK_BOOTTIME doesn't; the difference between
    two ticks is the time slept.
  When the user is back (screensaver ends / device wakes), it was a break if they were away at least
  `break_min` since the last touch. Then both timers restart from that moment — the next 45 minutes
  count from when the user is back, not from when the break ended.
  NOT used, on purpose: screen dimming (no dim state is exposed; the brightness ramp varies and adaptive
  brightness interferes) and Steam's friends IdleTracker (it misses most in-game controller input).

The frontend reads the screensaver delays from Steam's settings and sends them (set_steam_info),
since only it can see Steam's settings store. The backend picks the battery or plugged-in delay by
the current power source.

Events to the frontend: "reminder" {kind: "break"|"eye", followup, break_min, sound}, "state" (panel),
  "settings" (after any change, so the break-screen triggers know the per-game exceptions).
The break screen (frontend) reports start_break() / end_break(completed): while it is open no
reminders fire; finishing it (dismissed after the countdown) is a break, and the timers restart at
that press; leaving it early is not a break but answers the reminder (see Timers.skip_break).

Callable: get_state(), set_setting(key, value), set_steam_info(info), snooze(minutes),
  start_break(), end_break(completed), set_game_break_screen(appid, show), get_custom_image(),
  get_image_folder(appid),
  test_reminder(kind), debug_advance(minutes) (testing only: makes `minutes` of play pass at once).
Files in DECKY_PLUGIN_SETTINGS_DIR: settings.json (user settings), state.json (timers, so a Decky
  restart keeps the current cycle; if the plugin was gone for at least a break, a fresh cycle starts).
"""
import asyncio
import base64
import json
import os
import random
import re
import time
import urllib.request

import decky

FOLLOW_UP_MIN = 10              # "once"/"until_break": minutes until the follow-up reminder
EYE_QUIET_MIN = 10              # no eye break this close before or after a break reminder
EYE_QUIET_START_MIN = 15        # "sometimes": no eye break this soon after a period starts
SOMETIMES_CHANCE = 0.5          # "sometimes": share of reminder periods that get an eye break
TICK_SEC = 1.0
SCREENSAVER_POLL_SEC = 2.0
MIN_SUSPEND_SEC = 5.0           # shorter clock gaps are scheduling noise, not sleep
BREAK_SCREEN_GRACE_SEC = 2 * 3600  # safety net: a break screen open this much longer than a break is stale
SAVE_EVERY_SEC = 30.0
CEF_TARGETS_URL = "http://127.0.0.1:8080/json"
SCREENSAVER_TITLE = "Steam Screensaver"

DEFAULT_SETTINGS = {
    "interval_min": 45, "break_min": 4, "repeat": "once", "sound_break": True,
    "eye_mode": "sometimes", "eye_interval_min": 20, "sound_eye": False,
    "sound_break_over": True, "background": "night",
    "custom_image": "",                 # path of the "custom" background image
    "no_break_screen_games": [],        # app ids whose Steam button never opens the break screen
    "travel_mode": "auto",              # travel tips: off / auto (airplane mode or a travel network) / always
    "travel_airplane": True,            # with "auto": airplane mode counts as travelling
    "travel_networks": [],              # network names (e.g. a phone hotspot) that mean "travelling"
}
RANGES = {"interval_min": (15, 60), "break_min": (1, 15), "eye_interval_min": (10, 30)}
CHOICES = {"repeat": ("off", "once", "until_break"), "eye_mode": ("off", "sometimes", "regular"),
           "background": ("night", "sunset", "forest", "ocean", "game", "custom"),
           "travel_mode": ("off", "auto", "always")}
STEAM_USERDATA = os.path.join(decky.DECKY_USER_HOME, ".local", "share", "Steam", "userdata")
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
MAX_IMAGE_BYTES = 15 * 1024 * 1024
SETTINGS_FILE = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "settings.json")
STATE_FILE = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "state.json")
NETWORK_TYPES = ("802-11-wireless", "802-3-ethernet", "bluetooth", "gsm", "cdma")  # not loopback, VPN, …
MAX_TRAVEL_NETWORKS = 20


def clean_setting(key: str, value):
    """The value for a setting, validated and clamped; raises ValueError for unknown keys/values."""
    if key not in DEFAULT_SETTINGS:
        raise ValueError(f"unknown setting {key!r}")
    if key in RANGES:
        low, high = RANGES[key]
        return max(low, min(high, int(value)))
    if key in CHOICES:
        if value not in CHOICES[key]:
            raise ValueError(f"{key} must be one of {CHOICES[key]}")
        return value
    if key == "custom_image":
        if value and os.path.splitext(str(value))[1].lower() not in IMAGE_TYPES:
            raise ValueError(f"custom_image must be one of {sorted(IMAGE_TYPES)}")
        return str(value)
    if key == "no_break_screen_games":
        return sorted({int(appid) for appid in value if int(appid) > 0})
    if key == "travel_networks":
        names = sorted({str(name)[:64] for name in value if str(name).strip()})
        return names[:MAX_TRAVEL_NETWORKS]
    return bool(value)


def parse_active_network(nmcli_output: str) -> str | None:
    """The name of the first real network in `nmcli -t -f NAME,TYPE connection show --active` (for Wi-Fi
    that is normally the network's name, e.g. a phone hotspot's). nmcli -t escapes ":" and "\\" in names."""
    for line in nmcli_output.splitlines():
        fields = re.split(r"(?<!\\):", line)
        if len(fields) >= 2 and fields[-1] in NETWORK_TYPES:
            name = ":".join(fields[:-1]).replace("\\:", ":").replace("\\\\", "\\")
            return name or None
    return None


async def current_network() -> str | None:
    """The network the device is on now, via NetworkManager; None when offline or nmcli fails."""
    env = {k: v for k, v in os.environ.items() if k != "LD_LIBRARY_PATH"}  # Decky's libs break host tools
    try:
        proc = await asyncio.create_subprocess_exec(
            "nmcli", "-t", "-f", "NAME,TYPE", "connection", "show", "--active",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env)
        out, _ = await asyncio.wait_for(proc.communicate(), 3)
    except (OSError, asyncio.TimeoutError):
        return None
    return parse_active_network(out.decode(errors="replace"))


class Timers:
    """The reminder schedule. Pure logic: every method takes `now` (wall-clock seconds)."""

    def __init__(self, settings: dict, now: float, saved: dict | None = None, rng: random.Random | None = None):
        self.settings = settings
        self.rng = rng or random.Random()
        if saved:
            self.cycle_start = saved["cycle_start"]
            self.period_start = saved.get("period_start", self.cycle_start)
            self.round_start = saved.get("round_start", self.period_start)
            self.main_due = saved["main_due"]
            self.eye_anchor = saved["eye_anchor"]
            self.eye_next = saved.get("eye_next")
            self.last_reminder = saved.get("last_reminder")
            self.fired = saved["fired"]
            self.break_pending = saved["break_pending"]
            self.last_break = saved.get("last_break")
        else:
            self.last_break = None
            self.start_cycle(now)

    def start_cycle(self, now: float):
        """A fresh stretch of play begins (after a break, or on first start)."""
        self.cycle_start = now
        self.round_start = now              # the current round's full interval counts from here
        self.main_due = now + self.settings["interval_min"] * 60
        self.fired = 0                      # break reminders since the last full interval
        self.break_pending = False          # a break reminder was shown and no break taken yet
        self.last_reminder = None           # when the last break reminder was shown
        self._new_period(now)

    def _new_period(self, now: float):
        """The stretch until the next full-interval break reminder begins: restart the eye breaks."""
        self.period_start = now
        self.eye_anchor = now               # "regular": next eye break eye_interval_min after this
        self._plan_sometimes(now)

    def _plan_sometimes(self, now: float):
        """"sometimes": maybe one eye break at a random moment in the quiet middle of this period."""
        self.eye_next = None
        if self.settings["eye_mode"] != "sometimes":
            return
        low = max(self.period_start + EYE_QUIET_START_MIN * 60, now)
        high = self.main_due - EYE_QUIET_MIN * 60
        if high > low and self.rng.random() < SOMETIMES_CHANCE:
            self.eye_next = self.rng.uniform(low, high)

    @property
    def eye_due(self) -> float | None:
        mode = self.settings["eye_mode"]
        if mode == "regular":
            return self.eye_anchor + self.settings["eye_interval_min"] * 60
        return self.eye_next if mode == "sometimes" else None

    def _near_break_reminder(self, now: float) -> bool:
        return (self.main_due - now < EYE_QUIET_MIN * 60
                or self.last_reminder is not None and now - self.last_reminder < EYE_QUIET_MIN * 60)

    def due(self, now: float) -> list[dict]:
        """Reminders due at `now` (at most one), with the schedule moved on past them."""
        s = self.settings
        if now >= self.main_due:
            followup = self.fired > 0
            if not followup:
                self.round_start = now      # the next round counts from here, not from the follow-up
            self.fired += 1
            self.break_pending = True
            self.last_reminder = now
            if s["repeat"] == "until_break" or (s["repeat"] == "once" and self.fired == 1):
                self.main_due = now + FOLLOW_UP_MIN * 60
            else:
                self.main_due = max(self.round_start + s["interval_min"] * 60, now + FOLLOW_UP_MIN * 60)
                self.fired = 0
                self._new_period(now)
            return [{"kind": "break", "followup": followup}]
        eye_due = self.eye_due
        if eye_due is not None and now >= eye_due:
            if s["eye_mode"] == "regular":
                self.eye_anchor = now
            else:
                self.eye_next = None
            if not self._near_break_reminder(now):
                return [{"kind": "eye", "followup": False}]
        return []

    def take_break(self, now: float):
        """A break was taken and the user is back at `now`: the next stretch of play starts."""
        self.start_cycle(now)
        self.last_break = now

    def back(self, now: float, last_touch: float) -> bool:
        """The user is back after being away since `last_touch`. True if that was a break."""
        if now - last_touch >= self.settings["break_min"] * 60:
            self.take_break(now)
            return True
        return False

    def skip_break(self):
        """The break screen was left early: not a break, but the reminder is answered (no reopening
        on the next Steam button press); the repeat setting decides when the next reminder comes."""
        self.break_pending = False

    def snooze(self, now: float, minutes: int):
        """Push the break reminder to at least `minutes` from now (never earlier than planned)."""
        self.main_due = max(self.main_due, now + minutes * 60)
        self.break_pending = False

    def settings_changed(self, key: str, now: float):
        if key == "interval_min" and self.fired == 0:
            self.main_due = self.round_start + self.settings["interval_min"] * 60  # may be due at once
            self._plan_sometimes(now)
        elif key == "eye_mode":
            self.eye_anchor = now
            self._plan_sometimes(now)

    def advance(self, seconds: float):
        """Testing: behave as if `seconds` more had been played (everything comes `seconds` sooner)."""
        self.cycle_start -= seconds
        self.period_start -= seconds
        self.round_start -= seconds
        self.main_due -= seconds
        self.eye_anchor -= seconds
        if self.eye_next is not None:
            self.eye_next -= seconds
        if self.last_reminder is not None:
            self.last_reminder -= seconds

    def saved(self) -> dict:
        return {"cycle_start": self.cycle_start, "period_start": self.period_start,
                "round_start": self.round_start, "main_due": self.main_due,
                "eye_anchor": self.eye_anchor, "eye_next": self.eye_next, "last_reminder": self.last_reminder,
                "fired": self.fired, "break_pending": self.break_pending, "last_break": self.last_break}


# --- system probes ------------------------------------------------------------------------------
def on_ac_power() -> bool:
    """True when a mains supply (charger) is online."""
    base = "/sys/class/power_supply"
    try:
        for name in os.listdir(base):
            try:
                with open(f"{base}/{name}/type") as f:
                    if f.read().strip() != "Mains":
                        continue
                with open(f"{base}/{name}/online") as f:
                    if f.read().strip() == "1":
                        return True
            except OSError:
                continue
    except OSError:
        pass
    return False


def screensaver_running() -> bool | None:
    """Whether Steam's screensaver page exists; None if Steam's CEF list can't be read."""
    try:
        with urllib.request.urlopen(CEF_TARGETS_URL, timeout=2) as response:
            targets = json.load(response)
        return any(t.get("title") == SCREENSAVER_TITLE for t in targets)
    except Exception:
        return None


def clocks() -> tuple[float, float, float]:
    """(wall, monotonic, boottime) — monotonic stops during suspend, boottime doesn't."""
    return time.time(), time.monotonic(), time.clock_gettime(time.CLOCK_BOOTTIME)


# --- the plugin ---------------------------------------------------------------------------------
class Plugin:
    async def _main(self):
        self.settings = self._load_settings()
        self.steam = {"screensaver_battery_sec": None, "screensaver_ac_sec": None, "screensaver_in_game": None}
        now = time.time()
        saved = self._load_state()
        if saved and 0 <= now - saved.get("last_alive", 0) < self.settings["break_min"] * 60:
            self.timers = Timers(self.settings, now, saved)
            decky.logger.info("continuing the current cycle")
        else:
            self.timers = Timers(self.settings, now)
            decky.logger.info("fresh cycle (no saved state, or the plugin was gone for at least a break)")
        self.away_since: float | None = None      # estimated last touch while the screensaver runs
        self.break_screen_since: float | None = None  # when the break screen opened
        self.screensaver: bool | None = None
        self.loop_task = asyncio.get_running_loop().create_task(self._loop())

    async def _unload(self):
        self.loop_task.cancel()
        self._save_state()

    # --- settings and state files ---
    def _load_settings(self) -> dict:
        settings = json.loads(json.dumps(DEFAULT_SETTINGS))  # a copy, lists included
        try:
            with open(SETTINGS_FILE) as f:
                saved = json.load(f)
            if "eye_mode" not in saved and "eye_enabled" in saved:  # 0.1.x had an on/off switch
                saved["eye_mode"] = "regular" if saved["eye_enabled"] else "off"
            for key, value in saved.items():
                try:
                    settings[key] = clean_setting(key, value)
                except (ValueError, TypeError):
                    pass
        except FileNotFoundError:
            pass
        except Exception:
            decky.logger.exception("settings.json unreadable; using defaults")
        return settings

    @staticmethod
    def _write_json(path: str, data: dict):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)

    def _load_state(self) -> dict | None:
        try:
            with open(STATE_FILE) as f:
                return json.load(f)
        except FileNotFoundError:
            return None
        except Exception:
            decky.logger.exception("state.json unreadable; starting fresh")
            return None

    def _save_state(self):
        try:
            self._write_json(STATE_FILE, {**self.timers.saved(), "last_alive": time.time()})
        except Exception:
            decky.logger.exception("saving state failed")

    # --- main loop ---
    def _screensaver_delay(self) -> int | None:
        """Seconds of no input before the screensaver starts on the current power source; None if unknown."""
        value = self.steam["screensaver_ac_sec" if on_ac_power() else "screensaver_battery_sec"]
        return int(value) if value is not None else None

    async def _loop(self):
        wall, mono, boot = clocks()
        last_poll = last_save = mono
        while True:
            try:
                await asyncio.sleep(TICK_SEC)
                prev_wall, prev_mono, prev_boot = wall, mono, boot
                wall, mono, boot = clocks()
                slept = (boot - prev_boot) - (mono - prev_mono)
                if slept >= MIN_SUSPEND_SEC:
                    # asleep since about the previous tick, or since the screensaver's last touch
                    last_touch = self.away_since if self.away_since is not None else prev_wall
                    self.away_since = None
                    await self._back(wall, last_touch, f"woke after sleeping {slept / 60:.1f} min")
                if mono - last_poll >= SCREENSAVER_POLL_SEC:
                    last_poll = mono
                    await self._check_screensaver(wall)
                if self.break_screen_since is not None and \
                        wall - self.break_screen_since > self.settings["break_min"] * 60 + BREAK_SCREEN_GRACE_SEC:
                    decky.logger.warning("break screen never reported its end; reminders resume")
                    self.break_screen_since = None
                if self.away_since is None and self.break_screen_since is None:
                    for reminder in self.timers.due(wall):
                        await self._remind(reminder)
                        await self._emit_state()
                if mono - last_save >= SAVE_EVERY_SEC:
                    last_save = mono
                    self._save_state()
            except asyncio.CancelledError:
                raise
            except Exception:
                decky.logger.exception("loop tick failed")

    async def _check_screensaver(self, now: float):
        running = await asyncio.to_thread(screensaver_running)
        if running is None or running == self.screensaver:
            return
        was, self.screensaver = self.screensaver, running
        if running and was is False:
            delay = self._screensaver_delay() or 0
            self.away_since = now - delay
            decky.logger.info("screensaver started: away since about %d min ago", delay // 60)
            await self._emit_state()
        elif not running and self.away_since is not None:
            last_touch, self.away_since = self.away_since, None
            await self._back(now, last_touch, "screensaver ended")

    async def _back(self, now: float, last_touch: float, why: str):
        away_min = (now - last_touch) / 60
        if self.timers.back(now, last_touch):
            decky.logger.info("%s: away %.1f min — break taken, timers restart", why, away_min)
            self._save_state()
        else:
            decky.logger.info("%s: away %.1f min — shorter than a break", why, away_min)
        await self._emit_state()

    async def _remind(self, reminder: dict):
        kind = reminder["kind"]
        sound = self.settings["sound_break" if kind == "break" else "sound_eye"]
        decky.logger.info("%s reminder%s", kind, " (follow-up)" if reminder["followup"] else "")
        await decky.emit("reminder", {**reminder, "break_min": self.settings["break_min"], "sound": sound})

    def _state(self) -> dict:
        t = self.timers
        return {
            "main_due": t.main_due, "eye_due": t.eye_due, "break_pending": t.break_pending,
            "last_break": t.last_break, "away": self.away_since is not None,
            "screensaver_delay_sec": self._screensaver_delay(), "on_ac": on_ac_power(),
            "screensaver_in_game": self.steam["screensaver_in_game"],
            "on_break_screen": self.break_screen_since is not None,
        }

    async def _emit_state(self):
        await decky.emit("state", self._state())

    # --- callables ---
    async def get_state(self) -> dict:
        return {"settings": self.settings, "state": self._state()}

    async def set_setting(self, key: str, value) -> dict:
        self.settings[key] = clean_setting(key, value)
        self.timers.settings_changed(key, time.time())
        self._write_json(SETTINGS_FILE, self.settings)
        self._save_state()
        await decky.emit("settings", self.settings)
        return await self.get_state()

    async def set_game_break_screen(self, appid: int, show: bool) -> dict:
        """Per-game exception: show=False keeps the Steam button from opening the break screen in that
        game (reminders still come; quitting the game still opens it)."""
        games = set(self.settings["no_break_screen_games"])
        (games.discard if show else games.add)(int(appid))
        return await self.set_setting("no_break_screen_games", sorted(games))

    async def get_network(self) -> str | None:
        """The current network's name, for "travel networks" (read on demand, never stored unless marked)."""
        return await current_network()

    async def set_travel_network(self, name: str, travel: bool) -> dict:
        """Mark (or unmark) a network as one that means travelling: with travel_mode "auto", breaks on it
        get travel tips."""
        names = set(self.settings["travel_networks"])
        (names.add if travel else names.discard)(str(name))
        return await self.set_setting("travel_networks", sorted(names))

    async def get_custom_image(self) -> str | None:
        """The custom background as a data: URL (the break page can't read local files); None if unset,
        missing, too big or not an image type we know."""
        path = self.settings["custom_image"]
        mime = IMAGE_TYPES.get(os.path.splitext(path)[1].lower()) if path else None
        try:
            if not mime or os.path.getsize(path) > MAX_IMAGE_BYTES:
                return None
            with open(path, "rb") as f:
                return f"data:{mime};base64,{base64.b64encode(f.read()).decode()}"
        except OSError:
            decky.logger.warning("custom background %s can't be read", path)
            return None

    async def get_image_folder(self, appid: int = 0) -> str:
        """Where the image picker should start: Steam's screenshots — most images on a handheld — which live
        in a hidden folder nobody would click through to (userdata/<user>/760/remote/<appid>/screenshots).
        The running game's screenshots if it has any, else the folder with one folder per game (named by
        app id), else the home folder."""
        try:
            remotes = [os.path.join(STEAM_USERDATA, user, "760", "remote") for user in os.listdir(STEAM_USERDATA)]
            remotes = [path for path in remotes if os.path.isdir(path)]
        except OSError:
            remotes = []
        if not remotes:
            return decky.DECKY_USER_HOME
        remote = max(remotes, key=os.path.getmtime)  # the account that took screenshots most recently
        game = os.path.join(remote, str(int(appid)), "screenshots")
        return game if appid and os.path.isdir(game) else remote

    async def set_steam_info(self, info: dict) -> dict:
        """Steam's screensaver settings, sent by the frontend (seconds; 0 = never)."""
        for key in self.steam:
            if key in info and info[key] is not None:
                self.steam[key] = bool(info[key]) if key == "screensaver_in_game" else max(0, int(info[key]))
        return self._state()

    async def snooze(self, minutes: int = 15) -> dict:
        self.timers.snooze(time.time(), int(minutes))
        decky.logger.info("snoozed %d min", int(minutes))
        self._save_state()
        return self._state()

    async def test_reminder(self, kind: str = "break"):
        await self._remind({"kind": "eye" if kind == "eye" else "break", "followup": False})

    async def start_break(self) -> dict:
        """The break screen opened (Steam button while a break was due, game exit, or "Start break now")."""
        self.break_screen_since = time.time()
        decky.logger.info("break screen opened")
        await self._emit_state()
        return self._state()

    async def end_break(self, completed: bool) -> dict:
        """The break screen closed: `completed` = dismissed after the countdown (a break, timers restart
        now); otherwise left early (not a break, the reminder counts as answered)."""
        now = time.time()
        minutes = (now - self.break_screen_since) / 60 if self.break_screen_since else 0
        self.break_screen_since = None
        if completed:
            self.timers.take_break(now)
            decky.logger.info("break screen finished after %.1f min — break taken, timers restart", minutes)
        else:
            self.timers.skip_break()
            decky.logger.info("break screen left early after %.1f min — not a break", minutes)
        self._save_state()
        await self._emit_state()
        return self._state()

    async def debug_advance(self, minutes: float) -> dict:
        """Testing only: as if `minutes` more of play had passed."""
        self.timers.advance(float(minutes) * 60)
        decky.logger.info("debug: advanced %.1f min", float(minutes))
        await self._emit_state()
        return self._state()
