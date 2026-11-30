/**
 * src/index.tsx — frontend of the Decky plugin "Go Touch Grass".
 *
 * The backend (main.py) keeps the timers and detects breaks (Steam's screensaver, sleep). This file:
 * - shows its "reminder" events as Steam toasts (sound per reminder type), registered in
 *   definePlugin so they work while the panel is closed;
 * - sends Steam's screensaver settings to the backend (only the frontend can read Steam's settings
 *   store): on load and every STEAM_SYNC_MS, when they changed;
 * - opens the break screen (breakScreen.tsx) when a break is due and the Steam button opens the
 *   Steam menu, when the game is quit, at once when no game runs, or from "Start break now";
 * - renders the panel: what's next, snooze, start a break, the settings, and how breaks are detected.
 * The "…" Quick Access menu never opens the break screen (people open it mid-match for brightness etc.).
 */
import {
  ButtonItem,
  DropdownItem,
  PanelSection,
  PanelSectionRow,
  SliderField,
  ToggleField,
  staticClasses,
} from "@decky/ui";
import { addEventListener, definePlugin, removeEventListener, routerHook, toaster } from "@decky/api";
import type { ToastData } from "@decky/api";
import {
  endBreak,
  getState,
  setSetting,
  setSteamInfo,
  snooze,
  testReminder,
  type Background,
  type EyeMode,
  type Reminder,
  type Repeat,
  type Settings,
  type State,
  type SteamInfo,
} from "./backend";
import { BREAK_ROUTE, BreakScreen, isBreakScreenOpen, openBreakScreen } from "./breakScreen";
import { useEffect, useState } from "react";
import { FaEye, FaSeedling } from "react-icons/fa";

const TOAST_MS = 8000;
const STEAM_SYNC_MS = 30_000;
const SNOOZE_MIN = 15;
const WATCH_MS = 250;
const MENU_STEAM = 1; // Steam's open side menu: 0 none, 1 Steam menu, 2 "…" Quick Access

/** The latest backend state, kept current for the triggers (the panel keeps its own copy). */
let latestState: State | null = null;

function runningAppId(): number {
  return Number((window as any).SteamUIStore?.MainRunningAppID) || 0;
}

function openSideMenu(): number {
  try {
    return (window as any).SteamUIStore.WindowStore.SteamUIWindows[0].MenuStore.GetOpenSideMenu() ?? 0;
  } catch {
    return 0;
  }
}
const iconStyle = { width: "100%", height: "100%", padding: "8px", boxSizing: "border-box" as const };

/** Marks a toast of ours that must not play a sound (see installSilentToasts). */
const SILENT_FLAG = "goTouchGrassSilent";

/**
 * Make `playSound: false` work for this plugin's toasts.
 *
 * Steam's toast popup calls NotificationStore.PlayNotificationSound(notification), which picks the
 * sound from Steam's settings for the notification's *type*, not from the toast itself — and Decky
 * gives all its toasts the same type, so Decky's `playSound: false` is ignored (seen on SteamOS 3.9.5).
 * This wraps that method on the store instance and skips the sound only for toasts carrying
 * SILENT_FLAG; every other toast goes through unchanged. Returns the function that undoes it.
 */
function installSilentToasts(): () => void {
  const store = (window as any).NotificationStore;
  if (typeof store?.PlayNotificationSound !== "function") return () => {};
  const hadOwn = Object.prototype.hasOwnProperty.call(store, "PlayNotificationSound");
  const previous = store.PlayNotificationSound;
  const wrapper = function (this: unknown, notification: any) {
    if (notification?.data?.[SILENT_FLAG]) return;
    return previous.call(this, notification);
  };
  store.PlayNotificationSound = wrapper;
  return () => {
    if (store.PlayNotificationSound !== wrapper) return; // wrapped again on top: ours stays harmless
    if (hadOwn) store.PlayNotificationSound = previous;
    else delete store.PlayNotificationSound;
  };
}

function showReminder(r: Reminder) {
  const isBreak = r.kind === "break";
  if (isBreak && !runningAppId()) return openBreakScreen(); // nothing to interrupt: the break starts now
  // one line: Steam cuts longer toast text off
  const body = !isBreak
    ? "Look far away for 20 seconds."
    : r.followup
      ? "Still due: press Steam to start."
      : `${r.break_min}-min break: press Steam to start.`;
  const toast: ToastData & { [SILENT_FLAG]: boolean } = {
    title: isBreak ? "Go touch grass" : "Eye break",
    body,
    logo: isBreak ? <FaSeedling style={iconStyle} /> : <FaEye style={iconStyle} />,
    duration: TOAST_MS,
    playSound: r.sound,
    showToast: true,
    [SILENT_FLAG]: !r.sound,
  };
  try {
    toaster.toast(toast);
  } catch (error) {
    console.error("Go Touch Grass: toast failed", error);
  }
}

/** Steam's screensaver settings (seconds, 0 = never), from its client settings store. */
function readSteamInfo(): SteamInfo {
  const s = (window as any).settingsStore?.m_ClientSettings ?? {};
  const num = (v: unknown) => (typeof v === "number" ? v : null);
  return {
    screensaver_battery_sec: num(s.system_idle_screensaver_battery_sec),
    screensaver_ac_sec: num(s.system_idle_screensaver_ac_sec),
    screensaver_in_game: typeof s.screensaver_while_ingame === "boolean" ? s.screensaver_while_ingame : null,
  };
}

function minutesUntil(epochSec: number): number {
  return Math.max(0, Math.ceil((epochSec * 1000 - Date.now()) / 60_000));
}

function inMinutes(epochSec: number): string {
  const m = minutesUntil(epochSec);
  return m <= 0 ? "now" : m === 1 ? "in 1 min" : `in ${m} min`;
}

/** How breaks are detected, in two parts: the rule (break length) and how it's noticed (screensaver delay). */
function detectionText(st: State, breakMin: number): { rule: string; how: string; warn: boolean } {
  const rule = `A break counts when you're away at least ${breakMin} min.`;
  const delay = st.screensaver_delay_sec;
  if (delay === null) return { rule, how: "Reading Steam's screensaver settings…", warn: false };
  const power = st.on_ac ? "plugged in" : "on battery";
  if (delay === 0)
    return {
      rule,
      how: `Steam's screensaver is off (${power}), so only sleep is noticed. Turn the screensaver on in Steam's settings to detect breaks.`,
      warn: true,
    };
  const delayMin = Math.round(delay / 60);
  let how = `Noticed when Steam's screensaver starts (after ${delayMin} min without input, ${power}) or the device sleeps`;
  how += delay > breakMin * 60 ? `, so breaks shorter than ${delayMin} min aren't counted.` : ".";
  if (st.screensaver_in_game === false) how += " The screensaver is set not to run during games, so then only sleep counts.";
  return { rule, how, warn: st.screensaver_in_game === false };
}

const small = { fontSize: "12px", lineHeight: "16px" };

function Content() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [state, setState] = useState<State | null>(null);
  const [, setClock] = useState(0);

  useEffect(() => {
    void getState().then((r) => {
      setSettings(r.settings);
      setState(r.state);
    });
    const listener = addEventListener<[State]>("state", setState);
    const timer = setInterval(() => setClock((c) => c + 1), 15_000); // keep "in N min" current
    return () => {
      removeEventListener("state", listener);
      clearInterval(timer);
    };
  }, []);

  const change = <K extends keyof Settings>(key: K) => (value: Settings[K]) => {
    setSettings((old) => (old ? { ...old, [key]: value } : old));
    void setSetting(key, value).then((r) => {
      setSettings(r.settings);
      setState(r.state);
    });
  };

  if (!settings || !state)
    return (
      <PanelSection>
        <PanelSectionRow>
          <div style={small}>Loading…</div>
        </PanelSectionRow>
      </PanelSection>
    );

  const soon = state.break_pending || minutesUntil(state.main_due) <= SNOOZE_MIN;
  const detection = detectionText(state, settings.break_min);

  return (
    <>
      <PanelSection title="Now">
        <PanelSectionRow>
          <div style={{ fontSize: "14px", lineHeight: "20px" }}>
            {state.away ? (
              "You're away: the screensaver is on."
            ) : state.break_pending ? (
              <b>Break due — {settings.break_min} min away from the screen.</b>
            ) : (
              <>Next break {inMinutes(state.main_due)}</>
            )}
            {/* "sometimes" stays a surprise; only the regular rhythm is shown */}
            {!state.away && settings.eye_mode === "regular" && state.eye_due !== null && (
              <div style={small}>Eye break {inMinutes(state.eye_due)}</div>
            )}
            {state.last_break && (
              <div style={{ ...small, opacity: 0.7 }}>
                Last break ended {new Date(state.last_break * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
              </div>
            )}
          </div>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={() => openBreakScreen()}>
            Start break now
          </ButtonItem>
        </PanelSectionRow>
        {soon && !state.away && (
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={() => void snooze(SNOOZE_MIN).then(setState)}>
              Snooze {SNOOZE_MIN} min
            </ButtonItem>
          </PanelSectionRow>
        )}
      </PanelSection>

      <PanelSection title="Breaks">
        <PanelSectionRow>
          <SliderField
            label="Remind every"
            value={settings.interval_min}
            min={15}
            max={60}
            step={5}
            showValue
            valueSuffix=" min"
            onChange={change("interval_min")}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <SliderField
            label="Break length"
            value={settings.break_min}
            min={1}
            max={15}
            step={1}
            showValue
            valueSuffix=" min"
            onChange={change("break_min")}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <DropdownItem
            label="If you keep playing"
            layout="below"
            rgOptions={[
              { data: "off", label: "Don't repeat" },
              { data: "once", label: "Remind once more (10 min)" },
              { data: "until_break", label: "Every 10 min until a break" },
            ]}
            selectedOption={settings.repeat}
            onChange={(o) => change("repeat")(o.data as Repeat)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ToggleField label="Sound" checked={settings.sound_break} onChange={change("sound_break")} />
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title="Break screen">
        <PanelSectionRow>
          <div style={small}>
            Opens when you press the Steam button while a break is due, when you quit the game, or right away
            when no game is running. Hold any button to end it early.
          </div>
        </PanelSectionRow>
        <PanelSectionRow>
          <DropdownItem
            label="Background"
            layout="below"
            rgOptions={[
              { data: "night", label: "Night" },
              { data: "sunset", label: "Sunset" },
              { data: "forest", label: "Forest" },
              { data: "ocean", label: "Ocean" },
              { data: "game", label: "Current game's art" },
            ]}
            selectedOption={settings.background}
            onChange={(o) => change("background")(o.data as Background)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ToggleField
            label="Sound when the break is over"
            checked={settings.sound_break_over}
            onChange={change("sound_break_over")}
          />
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title="Eye breaks">
        <PanelSectionRow>
          <DropdownItem
            label="How often"
            layout="below"
            rgOptions={[
              { data: "off", label: "Off" },
              { data: "sometimes", label: "Sometimes" },
              { data: "regular", label: "Regularly" },
            ]}
            selectedOption={settings.eye_mode}
            onChange={(o) => change("eye_mode")(o.data as EyeMode)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <div style={small}>
            A short note to look at something far away for 20 seconds.
            {settings.eye_mode === "sometimes" && " About every other break period, at a random moment, never close to a break reminder."}
          </div>
        </PanelSectionRow>
        {settings.eye_mode === "regular" && (
          <PanelSectionRow>
            <SliderField
              label="Every"
              value={settings.eye_interval_min}
              min={10}
              max={30}
              step={5}
              showValue
              valueSuffix=" min"
              onChange={change("eye_interval_min")}
            />
          </PanelSectionRow>
        )}
        {settings.eye_mode !== "off" && (
          <PanelSectionRow>
            <ToggleField label="Sound" checked={settings.sound_eye} onChange={change("sound_eye")} />
          </PanelSectionRow>
        )}
      </PanelSection>

      <PanelSection title="Break detection">
        <PanelSectionRow>
          <div style={{ fontSize: "13px", lineHeight: "18px" }}>
            <b>{detection.rule}</b>
            <div style={{ ...small, marginTop: "4px", color: detection.warn ? "#ffc66d" : undefined }}>{detection.how}</div>
          </div>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={() => void testReminder("break")}>
            Show test reminder
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>
    </>
  );
}

/**
 * Open the break screen when a break is due and the user steps out of the game: the Steam button opens
 * the Steam menu, or the game is quit. Polls Steam's menu store and running app every WATCH_MS.
 */
function watchTriggers(): () => void {
  let menu = openSideMenu();
  let app = runningAppId();
  const timer = setInterval(() => {
    const newMenu = openSideMenu();
    const newApp = runningAppId();
    const due = !!latestState?.break_pending && !latestState.on_break_screen && !isBreakScreenOpen();
    if (due && newMenu === MENU_STEAM && menu !== MENU_STEAM) openBreakScreen();
    else if (due && app && !newApp) openBreakScreen(app); // quit the game: show its art
    menu = newMenu;
    app = newApp;
  }, WATCH_MS);
  return () => clearInterval(timer);
}

export default definePlugin(() => {
  const uninstallSilentToasts = installSilentToasts();
  routerHook.addRoute(BREAK_ROUTE, BreakScreen, { exact: true });
  const onState = addEventListener<[State]>("state", (s) => (latestState = s));
  void getState().then(({ state }) => {
    latestState = state;
    // no break screen can be open while the plugin loads (e.g. after a Steam restart): tell the backend
    if (state.on_break_screen && !isBreakScreenOpen()) void endBreak(false).then((s) => (latestState = s));
  });
  const stopWatching = watchTriggers();
  const onReminder = addEventListener<[Reminder]>("reminder", showReminder);
  let lastSent = "";
  const syncSteam = () => {
    const info = readSteamInfo();
    const key = JSON.stringify(info);
    if (key !== lastSent)
      void setSteamInfo(info).then(
        () => (lastSent = key),
        (e) => console.error("Go Touch Grass: set_steam_info failed", e),
      );
  };
  syncSteam();
  const steamTimer = setInterval(syncSteam, STEAM_SYNC_MS);
  return {
    name: "Go Touch Grass",
    titleView: <div className={staticClasses.Title}>Go Touch Grass</div>,
    content: <Content />,
    icon: <FaSeedling />,
    onDismount() {
      removeEventListener("reminder", onReminder);
      removeEventListener("state", onState);
      stopWatching();
      routerHook.removeRoute(BREAK_ROUTE);
      clearInterval(steamTimer);
      uninstallSilentToasts();
    },
  };
});
