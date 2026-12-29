"""
tests/test_main.py — tests for main.py with a stub `decky` module and simulated clocks.

Run from the repo root:   python3 -I tests/test_main.py
"""
import asyncio
import json
import os
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_DIR = tempfile.mkdtemp(prefix="go-touch-grass-test-")
EMITTED: list[tuple[str, object]] = []


class _Logger:
    def __init__(self):
        self.lines: list[str] = []

    def _log(self, msg, *args):
        self.lines.append(msg % args if args else msg)

    info = warning = error = _log

    def exception(self, msg, *args):
        raise AssertionError("logged exception: " + (msg % args if args else msg))


async def _emit(event, *args):
    EMITTED.append((event, args[0] if args else None))


decky = types.ModuleType("decky")
decky.DECKY_PLUGIN_SETTINGS_DIR = SETTINGS_DIR
decky.DECKY_USER_HOME = tempfile.mkdtemp(prefix="go-touch-grass-home-")
decky.logger = _Logger()
decky.emit = _emit
sys.modules["decky"] = decky
sys.path.insert(0, os.path.dirname(HERE))
import main  # noqa: E402

MIN = 60.0
DEFAULTS = dict(main.DEFAULT_SETTINGS)


class FakeRng:
    """random.Random stand-in: `yes` decides the "sometimes" coin, the pick is the window's start."""

    def __init__(self, yes: bool):
        self.yes = yes

    def random(self):
        return 0.0 if self.yes else 0.99

    def uniform(self, low, high):
        return low


def timers(now=0.0, rng=None, **settings):
    return main.Timers({**DEFAULTS, **settings}, now, rng=rng or FakeRng(False))


def run_until(t: main.Timers, start: float, end: float, step: float = 1.0):
    """All reminders from start to end, as (minute, kind, followup)."""
    out, now = [], start
    while now <= end:
        for r in t.due(now):
            out.append((round(now / MIN, 2), r["kind"], r["followup"]))
        now += step
    return out


class TimerRules(unittest.TestCase):
    def test_default_eye_mode_is_sometimes(self):
        self.assertEqual(DEFAULTS["eye_mode"], "sometimes")

    def test_sometimes_picked_eye_break_in_the_quiet_middle(self):
        got = run_until(timers(rng=FakeRng(True)), 0, 101 * MIN)
        # period 0-45: eye window 15..35 -> 15; break 45, follow-up 55 starts the next period
        # (next break 90, counted from 45): window 70..80 -> 70
        self.assertEqual(got, [(15.0, "eye", False), (45.0, "break", False), (55.0, "break", True),
                               (70.0, "eye", False), (90.0, "break", False), (100.0, "break", True)])

    def test_sometimes_not_picked_no_eye_break(self):
        got = run_until(timers(rng=FakeRng(False)), 0, 101 * MIN)
        self.assertEqual([k for _, k, _ in got], ["break"] * 4)

    def test_sometimes_no_room_with_short_interval(self):
        got = run_until(timers(rng=FakeRng(True), interval_min=20, repeat="off"), 0, 61 * MIN)
        self.assertEqual([k for _, k, _ in got], ["break", "break", "break"])   # window 15..10 is empty

    def test_sometimes_random_respects_quiet_zones_and_rate(self):
        periods = eyes = 0
        for seed in range(200):
            t = main.Timers(dict(DEFAULTS), 0.0, rng=main.random.Random(seed))
            got = run_until(t, 0, 600 * MIN, step=10)
            breaks = [m for m, k, _ in got if k == "break"]
            full = [m for m, k, f in got if k == "break" and f]            # follow-ups start periods
            periods += 1 + len(full)
            for m, k, _ in got:
                if k == "eye":
                    eyes += 1
                    self.assertTrue(all(abs(m - b) >= 10 for b in breaks), (seed, m, breaks))
                    self.assertGreaterEqual(min([m] + [m - s for s in [0.0] + full if s <= m]), 15)
        self.assertTrue(0.4 < eyes / periods < 0.6, eyes / periods)          # about every other period

    def test_regular_at_20_skip_40_no_eye_right_after_followup(self):
        got = run_until(timers(eye_mode="regular"), 0, 101 * MIN)
        # 20 eye; 40 skipped (break in 5); 45 break; 55 follow-up starts the next period, eye 20 later
        # at 75; 90 break; 95 skipped (5 after it); 100 follow-up. Nothing 5 min after the follow-up.
        self.assertEqual(got, [(20.0, "eye", False), (45.0, "break", False), (55.0, "break", True),
                               (75.0, "eye", False), (90.0, "break", False), (100.0, "break", True)])

    def test_no_eye_break_right_after_a_snoozed_reminder(self):
        # 10-min eye breaks: anchor 40 (skipped, break in 5). Reminder at 45, snoozed at once to 60.1.
        # The eye break due at 50 is 10.1 min before the break but only 5 after the reminder: skip.
        t = timers(eye_mode="regular", eye_interval_min=10)
        run_until(t, 0, 45 * MIN)
        t.snooze(45.1 * MIN, 15)
        got = run_until(t, 46 * MIN, 59 * MIN)
        self.assertEqual(got, [])

    def test_regular_never_within_10_min_after_a_break_reminder(self):
        t = timers(eye_mode="regular", eye_interval_min=10, repeat="off")
        got = run_until(t, 0, 200 * MIN)
        breaks = [m for m, k, _ in got if k == "break"]
        for m, k, _ in got:
            if k == "eye":
                self.assertTrue(all(abs(m - b) >= 10 for b in breaks), (m, breaks))

    def test_eye_off(self):
        got = run_until(timers(eye_mode="off", rng=FakeRng(True)), 0, 101 * MIN)
        self.assertEqual([k for _, k, _ in got], ["break"] * 4)

    def test_once_keeps_the_rhythm(self):
        # ignoring a reminder doesn't push the next ones back: rounds at 45, 90, 135
        got = run_until(timers(eye_mode="off"), 0, 150 * MIN)
        self.assertEqual([m for m, *_ in got], [45.0, 55.0, 90.0, 100.0, 135.0, 145.0])
        self.assertEqual([f for *_, f in got], [False, True] * 3)

    def test_late_reminder_starts_the_round_when_it_came(self):
        # a reminder held back (e.g. a stale break screen) doesn't cause catch-up reminders after it
        t = timers(eye_mode="off")
        self.assertEqual(t.due(125 * MIN), [{"kind": "break", "followup": False}])
        got = run_until(t, 126 * MIN, 200 * MIN)
        self.assertEqual([m for m, *_ in got], [135.0, 170.0, 180.0])

    def test_follow_up_gap_with_the_shortest_interval(self):
        # 15-min rounds: the next round would be at 30, only 5 after the follow-up at 25 -> 35
        got = run_until(timers(eye_mode="off", interval_min=15), 0, 40 * MIN)
        self.assertEqual([m for m, *_ in got], [15.0, 25.0, 35.0])

    def test_repeat_off_one_per_interval(self):
        got = run_until(timers(eye_mode="off", repeat="off"), 0, 140 * MIN)
        self.assertEqual([m for m, *_ in got], [45.0, 90.0, 135.0])

    def test_repeat_until_break_every_10(self):
        got = run_until(timers(eye_mode="off", repeat="until_break"), 0, 80 * MIN)
        self.assertEqual([m for m, *_ in got], [45.0, 55.0, 65.0, 75.0])

    def test_back_after_short_absence_is_not_a_break(self):
        t = timers()
        self.assertFalse(t.back(30 * MIN, 27 * MIN))       # 3 min < 4
        self.assertEqual(t.main_due, 45 * MIN)

    def test_break_restarts_both_timers_from_return(self):
        t = timers(eye_mode="regular")
        run_until(t, 0, 46 * MIN)                            # break reminder shown
        self.assertTrue(t.break_pending)
        # last touch at 46, back at 58 (12 min away): next break counts from 58
        self.assertTrue(t.back(58 * MIN, 46 * MIN))
        self.assertFalse(t.break_pending)
        self.assertEqual(t.main_due, (58 + 45) * MIN)
        self.assertEqual(t.eye_due, (58 + 20) * MIN)
        self.assertEqual(t.fired, 0)
        self.assertIsNone(t.last_reminder)

    def test_exactly_break_length_counts(self):
        self.assertTrue(timers().back(10 * MIN, 6 * MIN))

    def test_snooze_never_brings_reminder_earlier(self):
        t = timers()
        t.snooze(5 * MIN, 15)
        self.assertEqual(t.main_due, 45 * MIN)
        t.snooze(40 * MIN, 15)
        self.assertEqual(t.main_due, 55 * MIN)

    def test_snooze_after_first_reminder_replaces_followup(self):
        t = timers(eye_mode="off")
        run_until(t, 0, 46 * MIN)                            # first reminder at 45
        t.snooze(46 * MIN, 15)                               # -> 61, and it counts as the follow-up
        got = run_until(t, 47 * MIN, 120 * MIN)
        self.assertEqual(got[0], (61.0, "break", True))
        self.assertEqual(got[1][0], 90.0)                    # the next round still counts from 45

    def test_interval_change_before_reminder_reschedules_from_period_start(self):
        t = timers()
        t.settings["interval_min"] = 30
        t.settings_changed("interval_min", 10 * MIN)
        self.assertEqual(t.main_due, 30 * MIN)

    def test_switching_to_regular_restarts_eye_rhythm(self):
        t = timers(eye_mode="off")
        self.assertIsNone(t.eye_due)
        t.settings["eye_mode"] = "regular"
        t.settings_changed("eye_mode", 12 * MIN)
        self.assertEqual(t.eye_due, 32 * MIN)

    def test_switching_to_sometimes_plans_from_now(self):
        t = timers(eye_mode="off", rng=FakeRng(True))
        t.settings["eye_mode"] = "sometimes"
        t.settings_changed("eye_mode", 20 * MIN)
        self.assertEqual(t.eye_due, 20 * MIN)                # window max(15, now=20)..35

    def test_saved_state_round_trip(self):
        t = timers(rng=FakeRng(True))
        run_until(t, 0, 46 * MIN)
        copy = main.Timers(t.settings, 46 * MIN, t.saved(), rng=FakeRng(True))
        self.assertEqual(copy.saved(), t.saved())

    def test_state_saved_before_round_start_existed_still_loads(self):
        t = timers()
        old = {k: v for k, v in t.saved().items() if k != "round_start"}
        self.assertEqual(main.Timers(t.settings, 10 * MIN, old).round_start, t.period_start)

    def test_clean_setting_clamps_and_rejects(self):
        self.assertEqual(main.clean_setting("interval_min", 120), 60)   # the healthy maximum
        self.assertEqual(main.clean_setting("eye_interval_min", 5), 10)
        with self.assertRaises(ValueError):
            main.clean_setting("repeat", "always")
        with self.assertRaises(ValueError):
            main.clean_setting("eye_mode", "often")
        self.assertEqual(main.clean_setting("background", "game"), "game")
        self.assertEqual(main.clean_setting("background", "custom"), "custom")
        self.assertEqual(main.clean_setting("no_break_screen_games", ["5", 3, 5, 0]), [3, 5])
        with self.assertRaises(ValueError):
            main.clean_setting("background", "plaid")
        self.assertEqual(main.DEFAULT_SETTINGS["travel_mode"], "auto")
        self.assertIs(main.DEFAULT_SETTINGS["travel_airplane"], True)
        self.assertIs(main.clean_setting("travel_airplane", 0), False)
        for mode in ("off", "auto", "always"):
            self.assertEqual(main.clean_setting("travel_mode", mode), mode)
        with self.assertRaises(ValueError):
            main.clean_setting("travel_mode", True)
        self.assertEqual(main.clean_setting("travel_networks", ["b", "a", "b", " ", ""]), ["a", "b"])
        self.assertEqual(len(main.clean_setting("travel_networks", [f"n{i}" for i in range(50)])), 20)
        with self.assertRaises(ValueError):
            main.clean_setting("nope", 1)

    def test_parse_active_network(self):
        self.assertEqual(main.parse_active_network("HomeNet-5G:802-11-wireless\nlo:loopback\n"), "HomeNet-5G")
        self.assertEqual(main.parse_active_network("lo:loopback\nPhone hotspot:802-11-wireless\n"), "Phone hotspot")
        self.assertEqual(main.parse_active_network("Cafe\\: guest:802-11-wireless\n"), "Cafe: guest")
        self.assertEqual(main.parse_active_network("Wired connection 1:802-3-ethernet\n"), "Wired connection 1")
        self.assertIsNone(main.parse_active_network("lo:loopback\nwg0:wireguard\n"))
        self.assertIsNone(main.parse_active_network(""))


class FakeAudio:
    """Stands in for PipeWire and WirePlumber: the other apps' streams, and the saved mute per identity
    (saved on every change of a live stream, restored on a new stream of that identity)."""

    def __init__(self):
        self.streams: dict[int, dict] = {}                   # index -> {"mute", "identity"}
        self.saved: dict[str, bool] = {}
        self.next_index = 100

    def play(self, identity, mute=None) -> int:
        self.next_index += 1
        self.streams[self.next_index] = {"mute": self.saved.get(identity, False) if mute is None else mute,
                                         "identity": identity}
        return self.next_index

    def other_streams(self):
        return [{"index": i, **s} for i, s in self.streams.items()]

    def set_stream_mute(self, index, mute):
        if index not in self.streams:
            raise RuntimeError("no such stream")
        self.streams[index]["mute"] = mute
        if self.streams[index]["identity"]:
            self.saved[self.streams[index]["identity"]] = mute

    def saved_mute(self, identity):
        return self.saved.get(identity)

    async def stream_events(self):                            # no events unless a test sends one
        await asyncio.Event().wait()
        yield None


class FakeSystem:
    """Drives Plugin._loop: fake clocks (with suspends), fake screensaver, fake power source."""

    def __init__(self):
        self.wall = self.mono = self.boot = 1_000_000.0
        self.screensaver = False
        self.ac = False

    def clocks(self):
        return self.wall, self.mono, self.boot

    def play(self, seconds):
        self.wall += seconds
        self.mono += seconds
        self.boot += seconds

    def suspend(self, seconds):                              # monotonic stops, the others don't
        self.wall += seconds
        self.boot += seconds


class PluginScenarios(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        for name in os.listdir(SETTINGS_DIR):
            os.remove(os.path.join(SETTINGS_DIR, name))
        EMITTED.clear()
        decky.logger.lines.clear()
        self.sys = sysm = FakeSystem()
        main.clocks = sysm.clocks
        main.time.time = lambda: sysm.wall
        main.screensaver_running = lambda: sysm.screensaver
        main.on_ac_power = lambda: sysm.ac
        self.audio = audio = FakeAudio()
        main.other_streams, main.set_stream_mute = audio.other_streams, audio.set_stream_mute
        main.saved_mute, main.stream_events = audio.saved_mute, audio.stream_events
        self.plugin = main.Plugin()
        self.ticks = asyncio.Queue()

        async def fake_sleep(_seconds):                      # one loop tick per step() call
            await self.ticks.get()
        main.asyncio.sleep = fake_sleep
        main.asyncio.to_thread = lambda fn, *a: _done(fn(*a))
        await self.plugin._main()
        await self.plugin.set_steam_info({"screensaver_battery_sec": 300, "screensaver_ac_sec": 600,
                                          "screensaver_in_game": True})

    async def asyncTearDown(self):
        self.plugin.loop_task.cancel()
        self.plugin.watch_task.cancel()
        main.asyncio.sleep = _REAL_SLEEP

    async def step(self, seconds=1.0, suspend=0.0):
        """Let `seconds` pass (minus `suspend` asleep at the end) and run one loop tick."""
        self.sys.play(seconds - suspend)
        if suspend:
            self.sys.suspend(suspend)
        await self.ticks.put(None)
        for _ in range(5):
            await _REAL_SLEEP(0)

    async def play_minutes(self, minutes):
        for _ in range(int(minutes * 60 / 2)):
            await self.step(2)

    def reminders(self):
        return [(e[1]["kind"], e[1]["followup"]) for e in EMITTED if e[0] == "reminder"]

    async def test_screensaver_break_counts_from_last_touch(self):
        await self.play_minutes(30)
        self.sys.screensaver = True                          # 5 min after the last touch (battery)
        await self.play_minutes(1)
        self.assertTrue(self.plugin._state()["away"])
        self.sys.screensaver = False                         # user touches the screen
        await self.step(2)
        self.assertIn("screensaver ended: away 6.0 min — break taken, timers restart", decky.logger.lines)
        self.assertAlmostEqual(self.plugin.timers.main_due - self.sys.wall, 45 * MIN, delta=3)

    async def test_screensaver_uses_plugged_in_delay(self):
        self.sys.ac = True
        await self.play_minutes(5)
        self.sys.screensaver = True
        await self.step(2)
        self.assertAlmostEqual(self.sys.wall - self.plugin.away_since, 600, delta=3)

    async def test_no_reminders_while_away(self):
        await self.plugin.set_setting("eye_mode", "regular")
        await self.play_minutes(44)
        self.sys.screensaver = True
        await self.play_minutes(10)                          # break would be due at 45
        self.assertEqual(self.reminders(), [("eye", False)])  # only the eye break at 20

    async def test_short_sleep_is_not_a_break(self):
        await self.play_minutes(10)
        await self.step(32, suspend=30)                      # accidental power-button tap
        self.assertTrue(any("woke after sleeping 0.5 min" in l and "shorter" in l for l in decky.logger.lines))

    async def test_long_sleep_is_a_break(self):
        await self.plugin.set_setting("eye_mode", "regular")
        await self.play_minutes(40)
        await self.step(10 * MIN, suspend=10 * MIN - 1)
        self.assertTrue(any("woke after sleeping" in l and "break taken" in l for l in decky.logger.lines))
        await self.play_minutes(30)
        self.assertEqual(self.reminders(), [("eye", False), ("eye", False)])  # at 20, and 20 after waking

    async def test_sleep_during_screensaver_counts_from_screensaver_touch(self):
        await self.play_minutes(10)
        self.sys.screensaver = True
        await self.step(2)
        await self.step(60, suspend=58)                      # sleeps 1 min later, wakes after ~1 min
        self.assertTrue(any("woke after sleeping" in l and "away 6." in l and "break taken" in l
                            for l in decky.logger.lines))
        self.sys.screensaver = False                         # page goes away after waking: no double count
        await self.step(2)
        self.assertFalse(any("screensaver ended" in l for l in decky.logger.lines))

    async def test_eye_off_only_break_reminders(self):
        await self.plugin.set_setting("eye_mode", "off")
        await self.play_minutes(56)
        self.assertEqual(self.reminders(), [("break", False), ("break", True)])

    async def test_reminders_and_sounds(self):
        await self.plugin.set_setting("eye_mode", "regular")
        await self.play_minutes(56)
        self.assertEqual(self.reminders(), [("eye", False), ("break", False), ("break", True)])
        sounds = [e[1]["sound"] for e in EMITTED if e[0] == "reminder"]
        self.assertEqual(sounds, [False, True, True])        # eye silent, break with sound

    async def test_restart_keeps_cycle_unless_gone_for_a_break(self):
        await self.play_minutes(30)
        self.plugin._save_state()
        due = self.plugin.timers.main_due
        self.sys.play(2 * MIN)                               # Decky restarts within 2 min
        await self.plugin._main()
        self.assertEqual(self.plugin.timers.main_due, due)
        self.plugin._save_state()
        self.sys.play(20 * MIN)                              # device off for 20 min
        await self.plugin._main()
        self.assertAlmostEqual(self.plugin.timers.main_due - self.sys.wall, 45 * MIN, delta=1)

    async def test_no_reminders_while_break_screen_open(self):
        await self.plugin.set_setting("eye_mode", "off")
        await self.plugin.start_break()
        await self.play_minutes(50)                          # break would be due at 45
        self.assertEqual(self.reminders(), [])
        self.assertTrue(self.plugin._state()["on_break_screen"])

    async def test_finished_break_screen_is_a_break_from_the_dismissal(self):
        await self.plugin.set_setting("eye_mode", "off")
        await self.play_minutes(46)                          # reminder at 45 -> break due
        self.assertTrue(self.plugin.timers.break_pending)
        await self.plugin.start_break()
        await self.play_minutes(6)                           # countdown, then a while until the press
        await self.plugin.end_break(True)
        t = self.plugin.timers
        self.assertFalse(t.break_pending)
        self.assertEqual(t.last_break, self.sys.wall)
        self.assertEqual(t.main_due, self.sys.wall + 45 * MIN)
        self.assertIn("finished after 6.0 min", " ".join(decky.logger.lines))

    async def test_break_screen_left_early_is_not_a_break_but_answers_the_reminder(self):
        await self.plugin.set_setting("eye_mode", "off")
        await self.play_minutes(46)                          # reminder at 45, follow-up planned at 55
        due = self.plugin.timers.main_due
        await self.plugin.start_break("Steam button")
        await self.play_minutes(1)
        await self.plugin.end_break(False, "left the page")
        t = self.plugin.timers
        self.assertFalse(t.break_pending)                    # Steam button won't reopen it
        self.assertIsNone(t.last_break)
        self.assertEqual(t.main_due, due)                    # the follow-up still comes
        await self.play_minutes(9)
        self.assertEqual(self.reminders(), [("break", False), ("break", True)])
        log = " ".join(decky.logger.lines)
        self.assertIn("break screen opened (Steam button)", log)
        self.assertIn("left early after 1.0 min (left the page)", log)

    async def test_break_mutes_other_sound_and_gives_it_back(self):
        game = self.audio.play("application.name=RetroArch")
        own = self.audio.play("application.name=Firefox", mute=True)     # muted by the user: not ours
        await self.plugin.start_break()
        self.assertTrue(self.audio.streams[game]["mute"])
        late = self.audio.play("media.name=Playback Stream")             # starts to play during the break
        await self.step(2)
        self.assertTrue(self.audio.streams[late]["mute"])
        await self.plugin.end_break(False)
        self.assertFalse(self.audio.streams[game]["mute"])
        self.assertFalse(self.audio.streams[late]["mute"])
        self.assertTrue(self.audio.streams[own]["mute"])                 # still as the user left it
        await self.play_minutes(0.1)                                     # WirePlumber saved the unmutes
        self.assertEqual(self.plugin.sound.leftovers, set())
        self.assertEqual(json.load(open(main.MUTED_FILE)), [])

    async def test_mute_by_someone_else_right_after_the_break_is_left_alone(self):
        game = self.audio.play("application.name=RetroArch")
        await self.plugin.start_break()
        await self.plugin.end_break(False)
        self.audio.set_stream_mute(game, True)       # e.g. another plugin, for a menu opened at once
        await self.play_minutes(0.2)                 # our own unmute isn't "saved" yet: still a left-over
        self.assertTrue(self.audio.streams[game]["mute"])

    async def test_stale_left_over_does_not_undo_a_later_mute_by_someone_else(self):
        game = self.audio.play("application.name=RetroArch")
        await self.plugin.start_break()
        del self.audio.streams[game]                 # quit during the break: a left-over stays
        await self.plugin.end_break(False)
        self.audio.saved["application.name=RetroArch"] = True
        again = self.audio.play("application.name=RetroArch", mute=False)  # starts unmuted all the same
        self.plugin.settle_at = self.sys.mono
        await self.play_minutes(0.2)                 # seen unmuted for a while: cleared
        self.audio.streams[again]["mute"] = True     # now another plugin mutes it for a menu
        self.plugin.settle_at = self.sys.mono
        await self.play_minutes(0.2)
        self.assertTrue(self.audio.streams[again]["mute"])

    async def test_stream_muted_before_the_break_is_never_unmuted(self):
        ours = self.audio.play("media.name=Playback Stream")
        theirs = self.audio.play("media.name=Playback Stream", mute=True)  # same identity, muted by the user
        await self.plugin.start_break()
        await self.plugin.end_break(False)
        await self.play_minutes(0.2)
        self.assertFalse(self.audio.streams[ours]["mute"])
        self.assertTrue(self.audio.streams[theirs]["mute"])

    async def test_break_mutes_nothing_when_switched_off(self):
        await self.plugin.set_setting("mute_others", False)
        game = self.audio.play("application.name=RetroArch")
        await self.plugin.start_break()
        await self.step(2)
        self.assertFalse(self.audio.streams[game]["mute"])
        await self.plugin.set_setting("mute_others", True)               # switched on during the break
        self.assertTrue(self.audio.streams[game]["mute"])
        await self.plugin.set_setting("mute_others", False)
        self.assertFalse(self.audio.streams[game]["mute"])

    async def test_game_quit_while_muted_is_unmuted_when_it_plays_again(self):
        game = self.audio.play("application.name=RetroArch")
        await self.plugin.start_break()
        del self.audio.streams[game]                                     # game quit during the break
        await self.plugin.end_break(False)
        await self.play_minutes(0.1)
        self.assertEqual(self.plugin.sound.leftovers, {"application.name=RetroArch"})
        self.assertEqual(json.load(open(main.MUTED_FILE)), ["application.name=RetroArch"])
        again = self.audio.play("application.name=RetroArch")            # next start: restored muted
        self.assertTrue(self.audio.streams[again]["mute"])
        self.plugin.settle_at = self.sys.mono                            # what a stream event does
        await self.step(1)
        self.assertFalse(self.audio.streams[again]["mute"])
        await self.play_minutes(0.1)                                     # saved as unmuted: forgotten
        self.assertEqual(self.plugin.sound.leftovers, set())
        self.audio.streams[again]["mute"] = True                         # muted by the user later
        self.plugin.settle_at = self.sys.mono
        await self.step(1)
        self.assertTrue(self.audio.streams[again]["mute"])               # not ours any more

    async def test_left_over_mute_survives_a_plugin_restart(self):
        game = self.audio.play("application.name=RetroArch")
        await self.plugin.start_break()
        del self.audio.streams[game]
        self.plugin.loop_task.cancel()                                   # plugin dies during the break
        self.plugin.watch_task.cancel()
        again = self.audio.play("application.name=RetroArch")
        await self.plugin._main()
        await self.step(1)
        self.assertFalse(self.audio.streams[again]["mute"])

    async def test_reminder_due_while_on_the_break_screen_is_answered_by_leaving_it(self):
        await self.plugin.set_setting("eye_mode", "off")
        await self.play_minutes(46)                          # reminder at 45, follow-up planned at 55
        await self.plugin.start_break()
        await self.play_minutes(12)                          # lingering: the follow-up came due at 55
        state = await self.plugin.end_break(False)           # left early at 58
        self.assertFalse(state["break_pending"])
        # the follow-up is passed over; the next round keeps its rhythm: 45 min after the first reminder
        self.assertAlmostEqual(state["main_due"] - self.sys.wall, (90 - 58) * MIN, delta=5)
        await self.play_minutes(5)
        self.assertEqual(self.reminders(), [("break", False)])   # nothing popped up after leaving
        await self.play_minutes(28)                          # 91 min: the next round's reminder
        self.assertEqual(self.reminders(), [("break", False), ("break", False)])

    async def test_first_reminder_due_while_on_the_break_screen_is_answered_too(self):
        await self.plugin.set_setting("eye_mode", "off")
        await self.play_minutes(44)
        await self.plugin.start_break()                      # "Start break now", a minute before the reminder
        await self.play_minutes(3)                           # 47: the reminder came due at 45
        state = await self.plugin.end_break(False)
        self.assertFalse(state["break_pending"])
        self.assertAlmostEqual(state["main_due"] - self.sys.wall, 10 * MIN, delta=5)  # its follow-up
        await self.play_minutes(11)
        self.assertEqual(self.reminders(), [("break", True)])

    async def test_stale_break_screen_lets_reminders_resume(self):
        await self.plugin.set_setting("eye_mode", "off")
        await self.plugin.start_break()                      # and the frontend never reports the end
        await self.play_minutes(4 + 121)
        self.assertFalse(self.plugin._state()["on_break_screen"])
        await self.play_minutes(5)                           # the overdue reminder comes at once
        self.assertEqual(self.reminders(), [("break", False)])

    async def test_per_game_break_screen_exception(self):
        await self.plugin.set_game_break_screen(413150, False)
        await self.plugin.set_game_break_screen(70, False)
        self.assertEqual(self.plugin.settings["no_break_screen_games"], [70, 413150])
        await self.plugin.set_game_break_screen(413150, True)
        self.assertEqual(self.plugin.settings["no_break_screen_games"], [70])
        with open(main.SETTINGS_FILE) as f:
            self.assertEqual(json.load(f)["no_break_screen_games"], [70])
        self.assertEqual([e[1]["no_break_screen_games"] for e in EMITTED if e[0] == "settings"][-1], [70])

    async def test_defaults_are_not_shared_between_loads(self):
        a, b = self.plugin._load_settings(), self.plugin._load_settings()
        a["no_break_screen_games"].append(1)
        self.assertEqual(b["no_break_screen_games"], [])
        self.assertEqual(main.DEFAULT_SETTINGS["no_break_screen_games"], [])

    async def test_custom_image_as_data_url(self):
        path = os.path.join(SETTINGS_DIR, "bg.png")
        with open(path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\nfake")
        self.assertIsNone(await self.plugin.get_custom_image())        # none chosen yet
        await self.plugin.set_setting("custom_image", path)
        url = await self.plugin.get_custom_image()
        self.assertTrue(url.startswith("data:image/png;base64,"), url[:40])
        os.remove(path)
        self.assertIsNone(await self.plugin.get_custom_image())        # file gone
        with self.assertRaises(ValueError):
            await self.plugin.set_setting("custom_image", "/home/deck/notes.txt")

    async def test_custom_image_too_big_is_ignored(self):
        path = os.path.join(SETTINGS_DIR, "big.jpg")
        with open(path, "wb") as f:
            f.write(b"x" * 2048)
        await self.plugin.set_setting("custom_image", path)
        old, main.MAX_IMAGE_BYTES = main.MAX_IMAGE_BYTES, 1024
        try:
            self.assertIsNone(await self.plugin.get_custom_image())
        finally:
            main.MAX_IMAGE_BYTES = old

    async def test_image_folder_prefers_the_games_screenshots(self):
        home = decky.DECKY_USER_HOME
        self.assertEqual(await self.plugin.get_image_folder(413150), home)           # no screenshots at all
        remote = os.path.join(main.STEAM_USERDATA, "12345678", "760", "remote")
        os.makedirs(os.path.join(remote, "413150", "screenshots"))
        self.assertEqual(await self.plugin.get_image_folder(413150), os.path.join(remote, "413150", "screenshots"))
        self.assertEqual(await self.plugin.get_image_folder(70), remote)             # game without screenshots
        self.assertEqual(await self.plugin.get_image_folder(0), remote)              # no game running

    async def test_old_eye_switch_migrates_to_eye_mode(self):
        for old_value, mode in ((True, "regular"), (False, "off")):
            with open(main.SETTINGS_FILE, "w") as f:
                json.dump({"eye_enabled": old_value}, f)
            self.assertEqual(self.plugin._load_settings()["eye_mode"], mode)

    async def test_settings_persist_and_validate(self):
        await self.plugin.set_setting("interval_min", 30)
        await self.plugin.set_setting("repeat", "off")
        with open(main.SETTINGS_FILE) as f:
            saved = json.load(f)
        self.assertEqual((saved["interval_min"], saved["repeat"]), (30, "off"))
        with self.assertRaises(ValueError):
            await self.plugin.set_setting("repeat", "sometimes")


_REAL_SLEEP = asyncio.sleep


def _done(value):
    future = asyncio.get_running_loop().create_future()
    future.set_result(value)
    return future


if __name__ == "__main__":
    unittest.main(verbosity=2)
