/**
 * src/index.tsx — frontend of the Decky plugin "Go Touch Grass".
 *
 * The backend (main.py) keeps the timers and detects breaks (Steam's screensaver, sleep). This file:
 * - shows its "reminder" events as Steam toasts (sound per reminder type), registered in
 *   definePlugin so they work while the panel is closed;
 * - sends Steam's screensaver settings to the backend (only the frontend can read Steam's settings
 *   store): on load and every STEAM_SYNC_MS, when they changed;
 * - opens the break screen (breakScreen.tsx) when a break is due and the Steam button is pressed (in
 *   place of the Steam menu, see interceptSteamButton), when the game is quit, at once when no game
 *   runs, or from "Start break now" — handing it the settings and the current network, which it looks
 *   up ahead while a break is due, so the screen shows complete at once;
 * - renders the panel: what's next, snooze, start a break, the running game's break-screen exception, the
 *   settings (incl. a custom background image via Decky's file picker), "Why?" notes with their sources, and
 *   what counts as a break.
 * The "…" Quick Access menu never opens the break screen (people open it mid-match for brightness etc.).
 */
import {
  ButtonItem,
  ConfirmModal,
  DropdownItem,
  Focusable,
  PanelSection,
  PanelSectionRow,
  SliderField,
  ToggleField,
  showModal,
  staticClasses,
} from "@decky/ui";
import { addEventListener, definePlugin, openFilePicker, removeEventListener, routerHook } from "@decky/api";
import type { FileSelectionType } from "@decky/api";
import {
  endBreak,
  getImageFolder,
  getNetwork,
  getState,
  setGameBreakScreen,
  setSetting,
  setSteamInfo,
  setTravelNetwork,
  snooze,
  testReminder,
  type Background,
  type EyeMode,
  type Reminder,
  type Repeat,
  type Settings,
  type State,
  type SteamInfo,
  type TravelMode,
} from "./backend";
import { travelTips, useAirplaneMode, watchAirplaneMode } from "./travel";
import { BREAK_ROUTE, BreakScreen, isBreakScreenOpen, openBreakScreen } from "./breakScreen";
import { iconStyle, installSilentToasts, showToast } from "./toasts";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { FaEye, FaSeedling } from "react-icons/fa";

const STEAM_SYNC_MS = 30_000;
const SNOOZE_MIN = 15;
const WATCH_MS = 250;
const NETWORK_REFRESH_MS = 60_000; // while a break is due: how often the current network is looked up
const NETWORK_FRESH_MS = 90_000; // an older answer isn't trusted: the break screen asks again itself
const MENU_STEAM = 1; // Steam's open side menu: 0 none, 1 Steam menu, 2 "…" Quick Access

/** The latest backend state and settings, kept current for the triggers (the panel keeps its own copy). */
let latestState: State | null = null;
let latestSettings: Settings | null = null;
/** The current network, looked up ahead while a break is due (the break screen's tip depends on it). */
let latestNetwork: { name: string | null; at: number } | null = null;

function refreshNetwork(): Promise<void> {
  return getNetwork().then(
    (name) => void (latestNetwork = { name, at: Date.now() }),
    () => void (latestNetwork = null),
  );
}

/** A break reminder was shown, no break taken yet, and the break screen isn't open. */
function breakDue(): boolean {
  return !!latestState?.break_pending && !latestState.on_break_screen && !isBreakScreenOpen();
}

/** Open the break screen with what is known already, so it shows complete in its first frame. */
function openBreak(how: string, appId?: number) {
  const s = latestSettings;
  const network =
    s && (s.travel_mode !== "auto" || s.travel_networks.length === 0)
      ? null // the network doesn't matter for the tip
      : latestNetwork && Date.now() - latestNetwork.at < NETWORK_FRESH_MS
        ? latestNetwork.name
        : undefined;
  openBreakScreen(how, { settings: s, network }, appId);
}

function runningAppId(): number {
  return Number((window as any).SteamUIStore?.MainRunningAppID) || 0;
}

function runningAppName(): string {
  return (window as any).SteamUIStore?.MainRunningApp?.display_name || "This game";
}

/** Whether the Steam button may open the break screen in the running game (its per-game exception). */
function breakScreenAllowedHere(): boolean {
  const app = runningAppId();
  return !app || !(latestSettings?.no_break_screen_games ?? []).includes(app);
}

function openSideMenu(): number {
  try {
    return (window as any).SteamUIStore.WindowStore.SteamUIWindows[0].MenuStore.GetOpenSideMenu() ?? 0;
  } catch {
    return 0;
  }
}

function showReminder(r: Reminder) {
  const isBreak = r.kind === "break";
  if (isBreak && !runningAppId()) {
    // nothing to interrupt: the break starts now (after one look at the network, for the tip)
    const open = () => openBreak("reminder, no game running");
    return void refreshNetwork().then(open, open);
  }
  if (isBreak) void refreshNetwork(); // ahead of the Steam button press
  // one line: Steam cuts longer toast text off
  const viaSteam = breakScreenAllowedHere(); // else this game has no break screen: just the reminder
  const body = !isBreak
    ? "Look far away for 20 seconds."
    : r.followup
      ? viaSteam
        ? "Still due: press Steam to start."
        : `Your ${r.break_min}-min break is still due.`
      : viaSteam
        ? `${r.break_min}-min break: press Steam to start.`
        : `${r.break_min}-min break due.`;
  showToast({
    title: isBreak ? "Go touch grass" : "Eye break",
    body,
    logo: isBreak ? <FaSeedling style={iconStyle} /> : <FaEye style={iconStyle} />,
    sound: r.sound,
  });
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

/**
 * A label from Steam's own settings pages, in Steam's language, so a note can name a switch the way the
 * user sees it there. `english` is used if Steam doesn't know the token (any more).
 */
function steamLabel(token: string, english: string): string {
  try {
    const text = (window as any).LocalizationManager?.LocalizeString?.(`#${token}`);
    return typeof text === "string" && text ? text : english;
  } catch {
    return english;
  }
}

/**
 * The ways to take a break, as the panel lists them under "Break length": what the user can do, with
 * the numbers of their settings — not how the plugin notices it. `note` is a warning when Steam's
 * screensaver settings rule one of the ways out.
 */
function breakWays(st: State, breakMin: number): { ways: string[]; note: string | null } {
  const ways = [`Sleep or power off for at least ${breakMin} min`];
  let note: string | null = null;
  const delay = st.screensaver_delay_sec; // null: Steam's settings not read yet
  const power = st.on_ac ? "plugged in" : "on battery";
  if (delay === 0) {
    const label = steamLabel("Settings_System_Idle_Screensaver_Label", "Start screensaver after");
    const page = steamLabel("Settings_Page_Power", "Power");
    note = `Steam's screensaver is off (${power}), so leaving the device untouched isn't noticed. Set "${label}" in Steam's ${page} settings.`;
  } else if (delay !== null) {
    // away time counts from the last touch, but is only noticed once the screensaver has started
    ways.push(
      delay > breakMin * 60
        ? `Leaving it untouched until the screensaver starts (${Math.round(delay / 60)} min ${power})`
        : `Leaving it untouched for ${breakMin} min`,
    );
    if (st.screensaver_in_game === false) {
      const label = steamLabel("Settings_Customization_Screensaver_WhileInGame", "Show screensavers when playing a game");
      const page = steamLabel("Settings_Page_Customization", "Customization");
      note = `"${label}" is off in Steam's ${page} settings, so in a game only sleep counts.`;
    }
  }
  ways.push("Finishing the break screen's countdown");
  return { ways, note };
}

const small = { fontSize: "12px", lineHeight: "16px" };

// Each claim checked against its source; strengths and limits are stated in the text itself.
const WHY = [
  {
    title: "Movement breaks",
    text:
      "Sitting still for long keeps blood sugar higher after meals. In short studies, a few minutes of light " +
      "walking every 20–30 minutes helped. The default here is 45 minutes as a compromise for gaming: set it " +
      "lower if you can.",
    source: "Dunstan et al., Diabetes Care (2012)",
  },
  {
    title: "Moving more overall",
    text:
      "In data from a million people, about 60–75 minutes of moderate activity a day offset the higher risk of " +
      "early death that comes with a lot of sitting. Observational, mostly people over 45.",
    source: "Ekelund et al., The Lancet (2016)",
  },
  {
    title: "Your neck",
    text:
      "Looking down at a handheld puts much more load on your neck: a computer model estimated about 5 kg with " +
      "the head upright and about 27 kg at a 60° tilt. A model, not measurements on people, but a reason to " +
      "look up and stretch.",
    source: "Hansraj, Surgical Technology International (2014)",
  },
  {
    title: "Eye breaks",
    text:
      "Focusing up close keeps the focusing muscles in your eyes tense, and concentrating can make you blink " +
      "less or less fully, so eyes get tired and dry. In a 2022 study, short breaks to look far away eased eye " +
      "strain, but only while people kept doing it.",
    source: "Talens-Estarelles et al., Contact Lens & Anterior Eye (2022); Chu & Rosenfield, Optom Vis Sci (2014)",
  },
  {
    title: "Actual grass",
    text:
      "For children, time outdoors protects their eyes: 40 extra minutes outside each school day lowered new " +
      "short-sightedness over three years from 40% to 30% of children.",
    source: "He et al., JAMA (2015)",
  },
];
const note = { fontSize: "0.8em", opacity: 0.7 };

/**
 * One focusable block of the "Why breaks?" text: the D-pad steps through them and the text scrolls along.
 * Measured in the dialog: a Focusable without an action can't take focus (TakeFocus() returned false), and
 * autoFocus loses against the dialog's own button, so the first block takes the focus right after mounting.
 */
function WhyBlock({ first, children }: { first?: boolean; children: ReactNode }) {
  const [focused, setFocused] = useState(false);
  const navRef = useRef<any>(null);
  useEffect(() => {
    if (!first) return;
    const timer = setTimeout(() => navRef.current?.TakeFocus?.(), 50);
    return () => clearTimeout(timer);
  }, []);
  return (
    <Focusable
      {...({ navRef } as object)}
      onActivate={() => {}}
      noFocusRing
      onGamepadFocus={() => setFocused(true)}
      onGamepadBlur={() => setFocused(false)}
      style={{
        padding: "6px 8px",
        marginBottom: "4px",
        borderRadius: "4px",
        background: focused ? "rgba(255, 255, 255, 0.07)" : "transparent",
      }}
    >
      {children}
    </Focusable>
  );
}

const DIALOG_BG = "14, 20, 27"; // Steam's dialog background (measured), for fades that blend into it
const SPACER_PX = 24;

/**
 * A scrolling text area that shows when there is more: the text fades out at an edge with more beyond it,
 * and "▼ More" sits at the bottom until the end is reached.
 */
function ScrollArea({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const [more, setMore] = useState({ up: false, down: false });
  const update = () => {
    const el = ref.current;
    if (!el) return;
    const up = el.scrollTop > 4;
    const down = el.scrollTop + el.clientHeight < el.scrollHeight - SPACER_PX - 4; // only the spacer left: done
    setMore((old) => (old.up === up && old.down === down ? old : { up, down }));
  };
  useEffect(() => {
    update();
    const timer = setTimeout(update, 150); // after fonts and layout settled
    return () => clearTimeout(timer);
  }, []);
  const edge = { position: "absolute" as const, left: 0, right: 0, pointerEvents: "none" as const };
  return (
    <div style={{ position: "relative" }}>
      <div ref={ref} onScroll={update} style={{ maxHeight: "55vh", overflowY: "auto", fontSize: "0.9em", lineHeight: "1.35" }}>
        {children}
        <div style={{ height: `${SPACER_PX}px` }} /* room so the bottom fade never covers the last lines */ />
      </div>
      {more.up && (
        <div style={{ ...edge, top: 0, height: "28px", background: `linear-gradient(rgb(${DIALOG_BG}), rgba(${DIALOG_BG}, 0))` }} />
      )}
      {more.down && (
        <div
          style={{
            ...edge,
            bottom: 0,
            height: "48px",
            background: `linear-gradient(rgba(${DIALOG_BG}, 0), rgb(${DIALOG_BG}) 75%)`,
            display: "flex",
            alignItems: "flex-end",
            justifyContent: "center",
            fontSize: "0.75em",
            opacity: 0.85,
          }}
        >
          ▼ More
        </div>
      )}
    </div>
  );
}

/**
 * The text scrolls inside the dialog (max 55% of the screen), so the dialog always fits: a version that
 * didn't opened scrolled down to its Close button with the title cut off. The first block takes the focus,
 * so it opens at the top (measured: title visible, scrollTop 0, focus on the first block).
 */
function showWhy() {
  showModal(
    <ConfirmModal
      strTitle="Why breaks?"
      strDescription={
        <>
          <ScrollArea>
          {WHY.map((why, i) => (
            <WhyBlock key={why.title} first={i === 0}>
              <b>{why.title}</b>
              <div>{why.text}</div>
              <div style={{ ...note, marginTop: "2px" }}>{why.source}</div>
            </WhyBlock>
          ))}
          </ScrollArea>
          {/* outside the scrolling text: always readable (inside, the focus could skip to Close before it) */}
          <div style={{ ...note, marginTop: "8px" }}>Short-term studies. General wellness advice, not medical advice.</div>
        </>
      }
      strOKButtonText="Close"
      bAlertDialog
    />,
  );
}

function fileName(path: string): string {
  return path.split("/").pop() || path;
}

function Content() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [state, setState] = useState<State | null>(null);
  const [, setClock] = useState(0);
  const airplane = useAirplaneMode();
  const [network, setNetwork] = useState<string | null>(null);

  useEffect(() => {
    void getState().then((r) => {
      setSettings(r.settings);
      setState(r.state);
    });
    const readNetwork = () => void getNetwork().then(setNetwork, () => setNetwork(null));
    readNetwork();
    const listener = addEventListener<[State]>("state", setState);
    const timer = setInterval(() => {
      setClock((c) => c + 1); // keep "in N min" current
      readNetwork();
    }, 15_000);
    return () => {
      removeEventListener("state", listener);
      clearInterval(timer);
    };
  }, []);

  const markNetwork = (name: string, travel: boolean) =>
    void setTravelNetwork(name, travel).then((r) => {
      setSettings(r.settings);
      setState(r.state);
    });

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
  const breaks = breakWays(state, settings.break_min);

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
          <ButtonItem layout="below" onClick={() => openBreakScreen("Start break now", { settings, network })}>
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

      {runningAppId() > 0 && (
        <PanelSection title={runningAppName()}>
          <PanelSectionRow>
            <ToggleField
              label="Break screen on Steam button"
              description="Off: only reminders in this game. Quitting it still opens the break screen."
              checked={!settings.no_break_screen_games.includes(runningAppId())}
              onChange={(show) =>
                void setGameBreakScreen(runningAppId(), show).then((r) => {
                  setSettings(r.settings);
                  setState(r.state);
                })
              }
            />
          </PanelSectionRow>
        </PanelSection>
      )}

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
          <div style={small}>
            <div style={{ fontSize: "13px", lineHeight: "18px", fontWeight: 700 }}>What counts as a break</div>
            {breaks.ways.map((way) => (
              <div key={way} style={{ display: "flex", gap: "6px", marginTop: "3px" }}>
                <span>•</span>
                <span>{way}</span>
              </div>
            ))}
            <div style={{ marginTop: "6px" }}>The next reminder counts from when you're back.</div>
            {breaks.note && <div style={{ marginTop: "6px", color: "#ffc66d" }}>{breaks.note}</div>}
          </div>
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
              { data: "custom", label: "Custom image" },
            ]}
            selectedOption={settings.background}
            onChange={(o) => change("background")(o.data as Background)}
          />
        </PanelSectionRow>
        {settings.background === "custom" && (
          <>
            <PanelSectionRow>
              <div style={small}>{settings.custom_image ? fileName(settings.custom_image) : "No image chosen yet."}</div>
            </PanelSectionRow>
            <PanelSectionRow>
              <ButtonItem
                layout="below"
                onClick={() =>
                  // starts in Steam's screenshots (the running game's if it has any): a hidden folder otherwise
                  void getImageFolder(runningAppId())
                    .then((folder) => openFilePicker(0 as FileSelectionType, folder, true, true, undefined, ["jpg", "jpeg", "png", "webp"]))
                    .then(
                      (picked) => change("custom_image")(picked.realpath || picked.path),
                      () => {}, // cancelled
                    )
                }
              >
                {settings.custom_image ? "Choose another image" : "Choose image"}
              </ButtonItem>
            </PanelSectionRow>
          </>
        )}
        <PanelSectionRow>
          <DropdownItem
            label="Travel tips"
            layout="below"
            rgOptions={[
              { data: "auto", label: "Automatic" },
              { data: "always", label: "Always" },
              { data: "off", label: "Off" },
            ]}
            selectedOption={settings.travel_mode}
            onChange={(o) => change("travel_mode")(o.data as TravelMode)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <div style={small}>
            For a seat on a plane, train, bus or car: leaves out tips that need a room, going outside or space
            around you.
            {settings.travel_mode === "auto" && " Automatic: when one of the switches below applies."}{" "}
            {travelTips(settings, network, airplane) ? "On now." : "Off now."}
          </div>
        </PanelSectionRow>
        {settings.travel_mode === "auto" && (
          <PanelSectionRow>
            <ToggleField
              label="In airplane mode"
              description={airplane ? "Airplane mode is on now." : "Airplane mode means I'm travelling"}
              checked={settings.travel_airplane}
              onChange={change("travel_airplane")}
            />
          </PanelSectionRow>
        )}
        {settings.travel_mode === "auto" && network !== null && (
          <PanelSectionRow>
            <ToggleField
              label="Travel network"
              description={`"${network}" means I'm travelling (e.g. your phone's hotspot)`}
              checked={settings.travel_networks.includes(network)}
              onChange={(on) => markNetwork(network, on)}
            />
          </PanelSectionRow>
        )}
        {settings.travel_mode === "auto" &&
          settings.travel_networks
            .filter((name) => name !== network)
            .map((name) => (
              <PanelSectionRow key={name}>
                <ButtonItem layout="below" onClick={() => markNetwork(name, false)}>
                  Forget travel network "{name}"
                </ButtonItem>
              </PanelSectionRow>
            ))}
        <PanelSectionRow>
          <ToggleField
            label="Quiet during the break"
            description="Mutes the game and other apps until you leave the break screen."
            checked={settings.mute_others}
            onChange={change("mute_others")}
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

      <PanelSection>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={() => void testReminder("break")}>
            Show test reminder
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={showWhy}>
            Why breaks?
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>
    </>
  );
}

/**
 * Make the Steam button open the break screen directly when a break is due, in place of Steam's menu.
 *
 * Every way of opening a side menu ends in MenuStore.OpenSideMenu(menu) (ToggleSideMenu and OpenMainMenu
 * call it; it sets m_eOpenSideMenu and plays the menu's sound). Waiting until the menu shows and closing
 * it again — what watchTriggers does, now only the fallback — lets the menu flash in and out with both
 * its sounds before the break screen comes, and anything that reacts to the menu reacts twice. So this
 * wraps the method and, for the main window's Steam menu with a break due, opens the break screen and
 * leaves the menu closed. Not while Steam itself suppresses menus (a game is closing). If anything here
 * fails, Steam's own method runs as always.
 *
 * The wrapper sits on the store's prototype, not on the store: other plugins put their wrappers on the
 * store and call the prototype's method from there, which would skip a wrapper of ours on the store
 * whenever they load after us.
 *
 * Returns the function that undoes it, or null if Steam's menu store isn't there (yet).
 */
function interceptSteamButton(): (() => void) | null {
  const mainStore = () => (window as any).SteamUIStore?.WindowStore?.SteamUIWindows?.[0]?.MenuStore;
  const store = mainStore();
  const proto = store && Object.getPrototypeOf(store);
  const original = proto?.OpenSideMenu;
  if (typeof original !== "function") return null;
  const wrapper = function (this: any, menu: number) {
    try {
      if (
        menu === MENU_STEAM &&
        this === mainStore() &&
        !(this.m_cSuppressRequests > 0) &&
        this.GetOpenSideMenu() !== MENU_STEAM &&
        breakDue() &&
        breakScreenAllowedHere()
      ) {
        openBreak("Steam button");
        return;
      }
    } catch (error) {
      console.error("Go Touch Grass: the Steam button couldn't open the break screen", error);
    }
    return original.call(this, menu);
  };
  proto.OpenSideMenu = wrapper;
  return () => {
    if (proto.OpenSideMenu === wrapper) proto.OpenSideMenu = original; // else wrapped again on top: leave it
  };
}

/**
 * Open the break screen when a break is due and the user steps out of the game: the Steam button
 * (interceptSteamButton; as a fallback, the Steam menu seen open), or the game is quit. Polls Steam's
 * menu store and running app every WATCH_MS, and looks up the network now and then while a break is due.
 */
function watchTriggers(): () => void {
  let menu = openSideMenu();
  let app = runningAppId();
  let stopIntercept = interceptSteamButton();
  let networkAt = 0;
  const timer = setInterval(() => {
    stopIntercept ??= interceptSteamButton(); // Steam's main window wasn't there yet
    const newMenu = openSideMenu();
    const newApp = runningAppId();
    const due = breakDue();
    if (due && Date.now() - networkAt >= NETWORK_REFRESH_MS) {
      networkAt = Date.now();
      void refreshNetwork();
    }
    if (due && newMenu === MENU_STEAM && menu !== MENU_STEAM && breakScreenAllowedHere()) openBreak("Steam menu seen open");
    else if (due && app && !newApp) openBreak("game quit", app); // (exception or not): show its art
    menu = newMenu;
    app = newApp;
  }, WATCH_MS);
  return () => {
    clearInterval(timer);
    stopIntercept?.();
  };
}

export default definePlugin(() => {
  const uninstallSilentToasts = installSilentToasts();
  routerHook.addRoute(BREAK_ROUTE, BreakScreen, { exact: true });
  const onState = addEventListener<[State]>("state", (s) => (latestState = s));
  const onSettings = addEventListener<[Settings]>("settings", (s) => (latestSettings = s));
  void getState().then(({ settings, state }) => {
    latestSettings = settings;
    latestState = state;
    // no break screen can be open while the plugin loads (e.g. after a Steam restart): tell the backend
    if (state.on_break_screen && !isBreakScreenOpen())
      void endBreak(false, "plugin loaded").then((s) => (latestState = s));
  });
  const stopWatching = watchTriggers();
  const stopAirplaneWatch = watchAirplaneMode();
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
      removeEventListener("settings", onSettings);
      stopWatching();
      stopAirplaneWatch();
      routerHook.removeRoute(BREAK_ROUTE);
      clearInterval(steamTimer);
      uninstallSilentToasts();
    },
  };
});
