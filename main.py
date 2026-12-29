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

Quiet during the break (`mute_others`, see OtherSound): while the break screen is open, every other
  app's sound is muted — the game's music keeps playing under the break screen otherwise — and comes back
  when the screen is left. Steam's own sound stays on: the "break over" sound is Steam's.

Callable: get_state(), set_setting(key, value), set_steam_info(info), snooze(minutes),
  start_break(how), end_break(completed, how), set_game_break_screen(appid, show), get_custom_image(),
  get_image_folder(appid),
  test_reminder(kind), debug_advance(minutes) (testing only: makes `minutes` of play pass at once).
Files in DECKY_PLUGIN_SETTINGS_DIR: settings.json (user settings), state.json (timers, so a Decky
  restart keeps the current cycle; if the plugin was gone for at least a break, a fresh cycle starts),
  muted.json (whose sound a break muted and WirePlumber may still remember as muted, see OtherSound).
"""
import asyncio
import base64
import ctypes
import json
import os
import random
import re
import signal
import subprocess
import time
import urllib.request

import decky

FOLLOW_UP_MIN = 10              # "once"/"until_break": minutes until the follow-up reminder
EYE_QUIET_MIN = 10              # no eye break this close before or after a break reminder
EYE_QUIET_START_MIN = 15        # "sometimes": no eye break this soon after a period starts
SOMETIMES_CHANCE = 0.5          # "sometimes": share of reminder periods that get an eye break
TICK_SEC = 1.0
SCREENSAVER_POLL_SEC = 2.0
MUTE_POLL_SEC = 2.0             # during a break: how often sound that started meanwhile is muted too
MIN_SUSPEND_SEC = 5.0           # shorter clock gaps are scheduling noise, not sleep
BREAK_SCREEN_GRACE_SEC = 2 * 3600  # safety net: a break screen open this much longer than a break is stale
SAVE_EVERY_SEC = 30.0
CEF_TARGETS_URL = "http://127.0.0.1:8080/json"
SCREENSAVER_TITLE = "Steam Screensaver"

DEFAULT_SETTINGS = {
    "interval_min": 45, "break_min": 4, "repeat": "once", "sound_break": True,
    "eye_mode": "sometimes", "eye_interval_min": 20, "sound_eye": False,
    "sound_break_over": True, "background": "night",
    "mute_others": True,                # games and apps are muted while the break screen is open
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
MUTED_FILE = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "muted.json")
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


HOST_ENV = {k: v for k, v in os.environ.items() if k != "LD_LIBRARY_PATH"}  # Decky's libs break host tools
HOST_ENV.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")          # where pactl finds PipeWire


async def current_network() -> str | None:
    """The network the device is on now, via NetworkManager; None when offline or nmcli fails."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "nmcli", "-t", "-f", "NAME,TYPE", "connection", "show", "--active",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=HOST_ENV)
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

    def skip_break(self, now: float):
        """The break screen was left early: not a break, but the reminder is answered (no reopening
        on the next Steam button press); the repeat setting decides when the next reminder comes.
        A reminder that came due while the break screen was open is answered with it: the schedule
        moves on past it as if it had been shown, so it doesn't pop up right after the screen was
        dismissed (with no game running it would reopen the screen at once)."""
        if now >= self.main_due:
            self.due(now)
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


# --- other apps' sound ----------------------------------------------------------------------------
STEAM_BINARIES = ("steam", "steamwebhelper")  # Steam's own sound stays on (the "break over" sound is its)
# WirePlumber remembers every stream's volume and mute under the stream's identity — the first of these
# properties it has (state-stream.lua, formKey) — and puts them back on the next stream with that identity.
WIREPLUMBER_STREAM_KEYS = ("application.id", "application.name", "media.name", "node.name")
# ...in this file, one "<escaped key>={json}" line per identity (wp-state.c escapes the key)
WIREPLUMBER_STREAM_STATE = os.path.join(
    os.environ.get("XDG_STATE_HOME") or os.path.join(decky.DECKY_USER_HOME, ".local", "state"),
    "wireplumber", "stream-properties")
# WirePlumber saves a changed mute a moment after the change; a stream that ends in between keeps the old one.
SAVED_MUTE_CHECK_SEC = 3.0


def pactl(*args: str) -> str:
    return subprocess.run(["pactl", *args], env=HOST_ENV, capture_output=True, text=True,
                          timeout=3, check=True).stdout


def stream_identity(props: dict) -> str | None:
    """A stream's identity as WirePlumber saves its mute under, e.g. "application.name=RetroArch"."""
    return next((f"{key}={props[key]}" for key in WIREPLUMBER_STREAM_KEYS if props.get(key)), None)


def other_streams() -> list[dict]:
    """The playing streams (PipeWire/Pulse sink-inputs) of everything but Steam — games, emulators,
    browsers, video players — as {"index", "mute", "identity"}. Left out: Steam's own sound, and the
    output of an effect or loopback (e.g. an equalizer all sound passes through): muting that would
    mute Steam too."""
    # native PipeWire streams carry no process properties themselves; their client does
    clients = {str(c.get("index")): c.get("properties", {}) for c in json.loads(pactl("-f", "json", "list", "clients"))}
    streams = []
    for stream in json.loads(pactl("-f", "json", "list", "sink-inputs")):
        props = stream.get("properties", {})
        if props.get("node.virtual") == "true" or props.get("node.link-group"):
            continue
        binary = (props.get("application.process.binary")
                  or clients.get(str(stream.get("client")), {}).get("application.process.binary"))
        if binary in STEAM_BINARIES:
            continue
        streams.append({"index": stream["index"], "mute": bool(stream.get("mute")),
                        "identity": stream_identity(props)})
    return streams


def set_stream_mute(index: int, mute: bool):
    pactl("set-sink-input-mute", str(index), "1" if mute else "0")


def saved_mute(identity: str) -> bool | None:
    """WirePlumber's saved mute for an output stream's identity; None if it has saved none.
    Raises OSError if its state can't be read."""
    prop, _, value = identity.partition("=")
    key = f"Output/Audio:{prop}:{value}"
    for char, escaped in (("\\", "\\\\"), (" ", "\\s"), ("=", "\\e"), ("[", "\\o"), ("]", "\\c")):
        key = key.replace(char, escaped)
    with open(WIREPLUMBER_STREAM_STATE) as f:
        for line in f:
            if line.startswith(key + "="):
                try:
                    return bool(json.loads(line[len(key) + 1:]).get("mute"))
                except (ValueError, AttributeError):
                    return None
    return None


def _end_with_plugin():
    """Runs in a child process before it starts: have the kernel end it when the plugin's process goes
    (prctl PR_SET_PDEATHSIG). Decky stops a plugin's process without waiting for its tasks to clean up,
    which would leave a long-running child like `pactl subscribe` behind on every reload."""
    ctypes.CDLL(None).prctl(1, signal.SIGTERM)


async def stream_events():
    """Yields whenever a playing stream appears or changes (`pactl subscribe`), until closed."""
    proc = await asyncio.create_subprocess_exec(
        "pactl", "subscribe", env=HOST_ENV, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        preexec_fn=_end_with_plugin)
    try:
        async for line in proc.stdout:
            if b"on sink-input" in line and (b"'new'" in line or b"'change'" in line):
                yield None
    finally:
        if proc.returncode is None:
            proc.kill()


class OtherSound:
    """Mutes every other app's sound for a break and gives it back afterwards — also to an app that ended
    while it was muted.

    That last part needs care: WirePlumber saves a stream's mute and restores it on the app's next stream,
    so a game that is quit during the break (or whose quitting opened the break screen) would start muted
    from then on. So the identities of the muted streams are written to `path` before muting ("left-overs"),
    and settle() — run a moment after the break, when the plugin loads, and whenever a stream appears while
    left-overs exist — unmutes a stream that came back muted under such an identity, and forgets the
    identities WirePlumber no longer has saved as muted.

    A saved mute is restored right when a stream starts, so only a stream's start is looked at. A stream
    is "cleared" — never unmuted by settle() any more — once it was unmuted here, was muted already when a
    break began, or has been seen unmuted for a few seconds: muted after that, it was muted by someone
    else (the user, or another plugin that mutes the game while a menu is open), whose mute is not ours
    to undo.
    """

    def __init__(self, path: str):
        self.path = path
        self.active = False                     # a break is on: mute() keeps muting what starts to play
        self.muted: dict[int, str | None] = {}  # stream index -> identity, muted for the break that is on
        self.cleared: set[int] = set()          # streams whose mute, if any, is someone else's (see above)
        self.seen: dict[int, float] = {}        # not cleared yet: stream index -> when first seen unmuted
        try:
            with open(path) as f:
                self.leftovers = {str(identity) for identity in json.load(f)}
        except (OSError, ValueError, TypeError):
            self.leftovers: set[str] = set()

    def _set_leftovers(self, identities: set[str]):
        if identities == self.leftovers:
            return
        self.leftovers = identities
        try:
            Plugin._write_json(self.path, sorted(identities))
        except OSError:
            decky.logger.exception("saving muted.json failed")

    def mute(self):
        """Mute what is playing now; called again while the break lasts, for sound that starts meanwhile."""
        self.active = True
        playing = other_streams()
        self.cleared |= {s["index"] for s in playing if s["mute"] and s["index"] not in self.muted}
        streams = [s for s in playing if not s["mute"] and s["index"] not in self.muted]
        if not streams:
            return
        # saved before muting, so a crash right after can't leave an unknown mute behind
        self._set_leftovers(self.leftovers | ({s["identity"] for s in streams} - {None}))
        for stream in streams:
            try:
                set_stream_mute(stream["index"], True)
            except Exception:                   # it ended meanwhile
                continue
            self.muted[stream["index"]] = stream["identity"]
        decky.logger.info("muted for the break: streams %s", sorted(self.muted))

    def unmute(self):
        """The break screen is gone: unmute exactly what mute() muted."""
        self.active = False
        for index in self.muted:
            try:
                set_stream_mute(index, False)
                self.cleared.add(index)
            except Exception:                   # it ended meanwhile: its saved mute stays, see settle()
                pass
        if self.muted:
            decky.logger.info("unmuted after the break: streams %s", sorted(self.muted))
        self.muted = {}

    def settle(self) -> bool:
        """Outside a break: take left-over mutes off streams that started with one, and forget the
        left-overs WirePlumber no longer has saved as muted. True if it should run again in a moment (a
        stream was unmuted and its saved state follows, or a stream isn't cleared yet)."""
        if self.active or not self.leftovers:
            return False
        again, now = False, clocks()[1]
        streams = other_streams()
        playing = {stream["index"] for stream in streams}
        self.cleared &= playing                              # forget the ones that ended
        self.seen = {index: at for index, at in self.seen.items() if index in playing}
        for stream in streams:
            index = stream["index"]
            if index in self.cleared:
                continue
            if stream["mute"]:
                if stream["identity"] in self.leftovers:
                    set_stream_mute(index, False)
                    self.cleared.add(index)
                    again = True
                    decky.logger.info("unmuted a left-over mute: stream %s (%s)", index, stream["identity"])
            elif now - self.seen.setdefault(index, now) >= SAVED_MUTE_CHECK_SEC:
                self.cleared.add(index)
            else:
                again = True
        still = set()
        for identity in self.leftovers:
            try:
                if saved_mute(identity):
                    still.add(identity)
            except OSError:                     # can't tell: keep it
                still.add(identity)
        if still:
            decky.logger.info("still saved as muted, unmuting when they play again: %s", sorted(still))
        self._set_leftovers(still)
        return again and bool(still)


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
        self.sound = OtherSound(MUTED_FILE)
        self.sound_lock = asyncio.Lock()
        self.have_leftovers = asyncio.Event()      # set while OtherSound has left-over mutes to watch for
        self.settle_at: float | None = None        # monotonic time of the next OtherSound.settle()
        if self.sound.leftovers:                   # from before a restart or crash
            self.have_leftovers.set()
            self.settle_at = clocks()[1]
        self.loop_task = asyncio.get_running_loop().create_task(self._loop())
        self.watch_task = asyncio.get_running_loop().create_task(self._watch_streams())

    async def _unload(self):
        self.loop_task.cancel()
        self.watch_task.cancel()
        await asyncio.gather(self.loop_task, self.watch_task, return_exceptions=True)  # let them clean up
        try:
            self.sound.unmute()
        except Exception:
            decky.logger.exception("unmuting on unload failed")
        self._save_state()

    # --- other apps' sound ---
    async def _sound(self, action: str) -> bool:
        """Run OtherSound.mute / unmute / settle off the event loop, one at a time. Never raises."""
        async with self.sound_lock:
            try:
                return bool(await asyncio.to_thread(getattr(self.sound, action)))
            except Exception:
                decky.logger.exception("sound: %s failed", action)
                return False
            finally:
                if self.sound.leftovers:
                    self.have_leftovers.set()
                else:
                    self.have_leftovers.clear()

    async def _unmute_after_break(self):
        await self._sound("unmute")
        if self.sound.leftovers:                   # WirePlumber saves the unmute a moment later
            self.settle_at = clocks()[1] + SAVED_MUTE_CHECK_SEC

    async def _watch_streams(self):
        """While left-over mutes exist, have them settled whenever a stream appears or changes: WirePlumber
        restores a saved mute just after a stream appears, which is a change. Nothing runs otherwise."""
        while True:
            await self.have_leftovers.wait()
            try:
                events = stream_events()
                try:
                    async for _ in events:
                        if not self.have_leftovers.is_set():
                            break
                        if self.settle_at is None:
                            self.settle_at = clocks()[1]
                finally:
                    await events.aclose()
            except asyncio.CancelledError:
                raise
            except Exception:
                decky.logger.exception("watching the streams failed")
            if self.have_leftovers.is_set():
                await asyncio.sleep(5)             # pactl ended (e.g. PipeWire restarted): subscribe again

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
        last_poll = last_save = last_mute = mono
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
                    await self._unmute_after_break()
                if self.sound.active and mono - last_mute >= MUTE_POLL_SEC:
                    last_mute = mono
                    await self._sound("mute")              # sound that started during the break
                if self.settle_at is not None and mono >= self.settle_at:
                    self.settle_at = mono + SAVED_MUTE_CHECK_SEC if await self._sound("settle") else None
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
        if key == "mute_others" and self.break_screen_since is not None:  # changed during a break
            if self.settings[key]:
                await self._sound("mute")
            else:
                await self._unmute_after_break()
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

    async def start_break(self, how: str = "") -> dict:
        """The break screen opened (Steam button while a break was due, game exit, or "Start break now").
        `how` names which, for the log only."""
        self.break_screen_since = time.time()
        decky.logger.info("break screen opened%s", f" ({how})" if how else "")
        if self.settings["mute_others"]:
            await self._sound("mute")
        await self._emit_state()
        return self._state()

    async def end_break(self, completed: bool, how: str = "") -> dict:
        """The break screen closed: `completed` = dismissed after the countdown (a break, timers restart
        now); otherwise left early (not a break, the reminder counts as answered). `how` names the way
        it was left, for the log only."""
        now = time.time()
        minutes = (now - self.break_screen_since) / 60 if self.break_screen_since else 0
        self.break_screen_since = None
        await self._unmute_after_break()
        if completed:
            self.timers.take_break(now)
            decky.logger.info("break screen finished after %.1f min — break taken, timers restart", minutes)
        else:
            self.timers.skip_break(now)
            decky.logger.info("break screen left early after %.1f min%s — not a break", minutes,
                              f" ({how})" if how else "")
        self._save_state()
        await self._emit_state()
        return self._state()

    async def debug_advance(self, minutes: float) -> dict:
        """Testing only: as if `minutes` more of play had passed."""
        self.timers.advance(float(minutes) * 60)
        decky.logger.info("debug: advanced %.1f min", float(minutes))
        await self._emit_state()
        return self._state()
