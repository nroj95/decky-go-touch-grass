/**
 * src/breakScreen.tsx — the full-screen break: countdown, one random tip, hold any button to leave early.
 *
 * It is a Steam page (a route added with routerHook), not an overlay: navigating to it brings Steam's
 * window over the running game exactly like opening the Library from the Steam menu does (the game keeps
 * running behind it; games that pause on focus loss pause), and the page has the controller's focus, so
 * nothing underneath reacts to buttons. Leaving goes one step back in the main window's history
 * (m_history.goBack) to exactly the page Steam showed before — with a game running that is /apprunning,
 * including Steam's own state for it — and, with a game running, calls SteamUIStore.NavigateToRunningApp()
 * (what Steam's own "Resume game" uses). Both lessons from the device: just NavigateToRunningApp left the
 * break page as Steam's current page behind the game, and it reappeared, dead, when the game was quit;
 * replacing it with the earlier path lost Steam's state and left a black "Abort game" screen on quitting.
 * As a safety net, a break page that mounts without an open break (e.g. from old history) leaves for the
 * Library at once, and holding a button always leaves.
 *
 * It is rendered through a portal into the body of the window the route lives in (not the plugin's own
 * window), so it covers Steam's header and footer too, not just the page area.
 *
 * The page must hold Steam's controller focus, or B reaches Steam as "back" and leaves it (seen on the
 * first try): it uses Steam's own pattern, autoFocus plus navRef.current.TakeFocus() after mounting, it
 * swallows D-pad moves, and takes the focus back if it slips to something else in Steam's window (D-pad
 * up reached the header's search field) — but not when it moved to another navigation tree, i.e. Steam's
 * own menus.
 *
 * Being outside Steam's navigation root in the DOM, the page doesn't pass the Steam and "…" buttons on to
 * Steam's root handler (OnRootButtonDown → OnHomeButtonPressed / OnQuickAccessButtonPressed →
 * MenuStore.ToggleSideMenu; measured: no menu call at all while the page had focus), so it makes those
 * two calls itself. The menus stay usable on the break screen, e.g. "Resume game" (which counts as
 * leaving early) or brightness in "…".
 *
 * Leaving early is not a break, and the reminders carry on as if the reminder had been ignored. A short,
 * silent toast says when the next one comes ("Break skipped. Next reminder in 10 min."), so that isn't a
 * surprise. A reminder that came due while the screen was open is answered by leaving it (the backend
 * moves on past it), so the toast names the one after; should one still be due within seconds, the
 * toast is left out, as the reminder itself appears.
 *
 * The screen should stand complete in its first frame — countdown, tip and all — instead of filling in
 * piece by piece: whoever opens it passes what is already known (the settings, the current network for
 * travel tips), and the portal is set up before the first paint (useLayoutEffect). Only what isn't known
 * yet is fetched after opening, as a fallback.
 *
 * Buttons come from SteamClient.Input.RegisterForControllerInputMessages (verified to report face buttons
 * and triggers while Steam UI has focus; the Steam and "…" buttons are not reported). A button that was
 * already held when the screen opened doesn't count (its press came before INPUT_GRACE_MS). Sticks are
 * not buttons here, so they never count.
 */
import { Focusable, GamepadButton, Navigation } from "@decky/ui";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { FaSeedling } from "react-icons/fa";
import {
  endBreak,
  getCustomImage,
  getNetwork,
  getState,
  startBreak,
  type Background,
  type Settings,
  type State,
} from "./backend";
import { iconStyle, showToast } from "./toasts";
import { travelTips } from "./travel";

export const BREAK_ROUTE = "/go-touch-grass/break";
const HOLD_MS = 5000; // long enough that a break isn't ended by accident
const INPUT_GRACE_MS = 400;
const HINT_FOR_FIRST_BREAKS = 3;
const DONE_SOUND = "/sounds/deck_ui_achievement_toast.wav";
const SKIPPED_TOAST_MS = 5000; // shorter than a reminder: the user is on the way back into the game
const SKIPPED_TOAST_MIN_SEC = 5; // a reminder due sooner than this shows up itself right away

/** homeOnly: needs a room, the outdoors or space around you, so it's left out of travel tips (see travel.ts). */
type Tip = { icon: string; text: string; homeOnly?: boolean };
const TIPS: Tip[] = [
  { icon: "👀", text: "If there's a window nearby, look at the farthest thing outside." },
  { icon: "👀", text: "Look at the farthest point you can see and let your eyes relax for 20 seconds." },
  { icon: "👀", text: "Close your eyes and take five slow, deep breaths." },
  { icon: "🦒", text: "Tuck your chin in, then slowly look up at the ceiling. 5 times." },
  { icon: "🦒", text: "Tilt your head toward each shoulder and hold for 10 seconds." },
  { icon: "💪", text: "Roll your shoulders back 10 times." },
  { icon: "💪", text: "Clasp your hands behind your back and open up your chest.", homeOnly: true },
  { icon: "💪", text: "Sit up straight and squeeze your shoulder blades together. Hold for 5 seconds, 5 times." },
  { icon: "💪", text: "Sit tall and gently twist to each side. Hold for 10 seconds." },
  { icon: "✋", text: "Spread your fingers wide, then make a tight fist. 10 times." },
  { icon: "✋", text: "Gently bend each wrist back and forward, 10 seconds each." },
  { icon: "✋", text: "Shake out your hands and wiggle your thumbs." },
  { icon: "🦶", text: "Point your toes, then pull them up toward you. 10 times." },
  { icon: "🦶", text: "Circle each ankle slowly, 10 times each way." },
  { icon: "🦵", text: "Feet flat on the floor: lift your heels, then your toes. 20 times." },
  { icon: "🦵", text: "Pull one knee up toward your chest and hold for 5 seconds. 5 times each leg." },
  { icon: "🚶", text: "Stand up and walk to another room.", homeOnly: true },
  { icon: "🚶", text: "Stand up, reach for the ceiling, then try to touch your toes.", homeOnly: true },
  { icon: "🚶", text: "If you can, stand up and walk around for a minute." },
  { icon: "🚶", text: "If you can, stand up and rise onto your toes and back down. 10 times." },
  { icon: "💧", text: "Drink some water." },
  { icon: "🪟", text: "Open a window and take a few deep breaths of fresh air.", homeOnly: true },
  { icon: "🌱", text: "Step outside for a moment. Actual grass optional.", homeOnly: true },
];

const BACKGROUNDS: Record<Exclude<Background, "game" | "custom">, string> = {
  night: "linear-gradient(160deg, #0b1026 0%, #1b2a4a 55%, #0e1a2b 100%)",
  sunset: "linear-gradient(160deg, #2b1055 0%, #7a2a6b 50%, #c8643a 100%)",
  forest: "linear-gradient(160deg, #0a1d12 0%, #1d4a2b 55%, #0d2717 100%)",
  ocean: "linear-gradient(160deg, #03202b 0%, #0b4f6c 55%, #052636 100%)",
};

// --- opening and closing (one break screen at a time) ---
const HOME = "/library/home";
/** What the opener already knows, so the screen needn't fetch it (network: undefined = not known). */
export type Known = { settings?: Settings | null; network?: string | null };
let session: { open: boolean; ended: boolean; appId: number; known: Known } = {
  open: false,
  ended: true,
  appId: 0,
  known: {},
};

function runningAppId(): number {
  return Number((window as any).SteamUIStore?.MainRunningAppID) || 0;
}

/** The history of Steam's main (gamepad UI) window, which the break page is a route of. */
function mainHistory(): any {
  return (window as any).SteamUIStore?.WindowStore?.SteamUIWindows?.[0]?.m_history;
}

/** Go back from the break page to the page Steam showed before it (only if the break page is showing). */
function backFromBreakPage() {
  const history = mainHistory();
  if (history?.location?.pathname !== BREAK_ROUTE) return;
  if (typeof history.goBack === "function") history.goBack();
  else Navigation.NavigateBack();
}

/**
 * Open the break screen. `appId` is the game whose art "Current game" shows (the running one by default);
 * `how` says what opened it, for the backend's log.
 */
export function openBreakScreen(how: string, known: Known = {}, appId: number = runningAppId()) {
  if (session.open) return;
  session = { open: true, ended: false, appId, known };
  void startBreak(how).catch((e) => console.error("Go Touch Grass: start_break failed", e));
  Navigation.CloseSideMenus();
  Navigation.Navigate(BREAK_ROUTE);
}

export function isBreakScreenOpen() {
  return session.open;
}

/**
 * Leave the break screen: completed = dismissed after the countdown (a break), else left early.
 * `navigate` = false when the user already left the page some other way (e.g. Home from the Steam menu).
 * `how` says how it was left, for the backend's log.
 */
function leaveBreakScreen(completed: boolean, how: string, navigate = true) {
  if (!session.ended) {
    // report once; leaving itself must always work
    const reported = endBreak(completed, how);
    void (completed ? reported : reported.then(showSkipped)).catch((e) =>
      console.error("Go Touch Grass: end_break failed", e),
    );
  }
  session.ended = true;
  session.open = false;
  if (!navigate) return;
  backFromBreakPage();
  if (runningAppId()) (window as any).SteamUIStore.NavigateToRunningApp();
}

/** After leaving early: say when the next break reminder comes (one line: Steam cuts longer text off). */
function showSkipped(state: State) {
  const seconds = state.main_due - Date.now() / 1000;
  if (seconds < SKIPPED_TOAST_MIN_SEC) return;
  showToast({
    title: "Go touch grass",
    body: `Break skipped. Next reminder in ${Math.ceil(seconds / 60)} min.`,
    logo: <FaSeedling style={iconStyle} />,
    sound: false,
    duration: SKIPPED_TOAST_MS,
  });
}

// --- helpers ---
function pickTip(travel: boolean): Tip {
  const tips = travel ? TIPS.filter((t) => !t.homeOnly) : TIPS;
  const last = localStorage.getItem("goTouchGrass.lastTipText");
  let i = Math.floor(Math.random() * tips.length);
  if (tips[i].text === last) i = (i + 1) % tips.length;
  localStorage.setItem("goTouchGrass.lastTipText", tips[i].text);
  return tips[i];
}

function countBreakShown(): number {
  const n = Number(localStorage.getItem("goTouchGrass.breaksShown") ?? 0) + 1;
  localStorage.setItem("goTouchGrass.breaksShown", String(n));
  return n;
}

function mmss(ms: number): string {
  const s = Math.max(0, Math.ceil(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

const DARKEN = "linear-gradient(rgba(5, 8, 16, 0.62), rgba(5, 8, 16, 0.78))"; // keeps text readable on images
let customImageCache: { path: string; url: string } | null = null; // the chosen image, as a data: URL

/** The image URL for "game" (the game's library hero) or "custom" (the chosen file); null otherwise. */
async function imageUrl(choice: Background | undefined, appId: number, customPath: string): Promise<string | null> {
  if (choice === "game") return appId ? `/assets/${appId}/library_hero.jpg` : null;
  if (choice !== "custom" || !customPath) return null;
  if (customImageCache?.path !== customPath) {
    const url = await getCustomImage(); // the break page can't read local files itself
    if (!url) return null;
    customImageCache = { path: customPath, url };
  }
  return customImageCache.url;
}

/** The background CSS; an image that is missing or fails to load falls back to Night. */
function useBackground(choice: Background | undefined, appId: number, customPath: string): string {
  const [image, setImage] = useState<string | null>(null);
  useEffect(() => {
    let current = true;
    setImage(null);
    void imageUrl(choice, appId, customPath).then((url) => {
      if (!url || !current) return;
      const img = new Image();
      img.onload = () => current && setImage(url);
      img.src = url;
    });
    return () => {
      current = false;
    };
  }, [choice, appId, customPath]);
  if (image) return `${DARKEN}, url("${image}") center / cover no-repeat`;
  return BACKGROUNDS[choice && choice !== "game" && choice !== "custom" ? choice : "night"];
}

// --- the page ---
export function BreakScreen() {
  const [stale] = useState(() => !session.open); // mounted without an open break, e.g. from old history
  const [known] = useState<Known>(() => (stale ? {} : session.known));
  const openedAt = useRef(Date.now());
  const [settings, setSettings] = useState<Settings | null>(known.settings ?? null);
  const [endAt, setEndAt] = useState<number | null>(() =>
    known.settings ? openedAt.current + known.settings.break_min * 60_000 : null,
  );
  const [now, setNow] = useState(Date.now());
  const [progress, setProgress] = useState(0);
  const [tip, setTip] = useState<Tip | null>(() =>
    // picked at once when the opener knew the settings and the network, else once they are fetched
    known.settings && known.network !== undefined ? pickTip(travelTips(known.settings, known.network)) : null,
  );
  const [showHint] = useState(() => !stale && countBreakShown() <= HINT_FOR_FIRST_BREAKS);
  const held = useRef(new Set<string>()); // buttons/touch pressed after the screen opened
  const holdSince = useRef<number | null>(null);
  const soundPlayed = useRef(false);
  const navRef = useRef<any>(null); // Steam's navigation node of the page
  const anchor = useRef<HTMLDivElement>(null); // in the route: tells which window the page renders in
  const [portalTarget, setPortalTarget] = useState<HTMLElement | null>(null);
  const background = useBackground(settings?.background, session.appId, settings?.custom_image ?? "");

  const done = endAt !== null && now >= endAt;
  const doneRef = useRef(false);
  doneRef.current = done;

  useLayoutEffect(() => {
    // before the first paint, so Steam's own header and footer never show
    if (!stale) setPortalTarget(anchor.current?.ownerDocument?.body ?? null);
  }, []);
  useEffect(() => {
    if (stale) Navigation.Navigate(HOME);
  }, []);
  const pageTree = useRef<string | null>(null); // Steam's navigation tree the page is in
  const keepFocus = () =>
    setTimeout(() => {
      const tree = (window as any).FocusNavController?.GetActiveNavTree?.();
      if (pageTree.current && tree?.m_ID !== pageTree.current) return; // a Steam menu has it: leave it
      const focused: Element | undefined = tree?.m_lastFocusNode?.m_element;
      if (!focused || !portalTarget?.contains(focused) || !navRef.current?.m_element?.contains?.(focused))
        navRef.current?.TakeFocus?.();
    }, 0);
  useEffect(() => {
    if (!portalTarget) return;
    const focus = setTimeout(() => {
      navRef.current?.TakeFocus?.(); // after Steam built its nav tree
      pageTree.current = (window as any).FocusNavController?.GetActiveNavTree?.()?.m_ID ?? null;
    }, 50);
    return () => clearTimeout(focus);
  }, [portalTarget]);

  useEffect(() => {
    // only what the opener didn't know
    const pickTipFor = (s: Settings) =>
      void getNetwork().then(
        (network) => setTip(pickTip(travelTips(s, network))),
        () => setTip(pickTip(travelTips(s, null))),
      );
    if (stale) {
      // leaving for the Library: nothing to show
    } else if (!settings) {
      void getState().then(({ settings }) => {
        setSettings(settings);
        setEndAt(openedAt.current + settings.break_min * 60_000);
        pickTipFor(settings);
      });
    } else if (!tip) pickTipFor(settings);
    const timer = setInterval(() => setNow(Date.now()), 100);
    return () => {
      clearInterval(timer);
      // left some other way (e.g. Steam menu): not a break; no-op if already left
      leaveBreakScreen(false, "left the page", false);
    };
  }, []);

  // break over: sound once
  useEffect(() => {
    if (done && !soundPlayed.current) {
      soundPlayed.current = true;
      if (settings?.sound_break_over) void new Audio(DONE_SOUND).play().catch(() => {});
    }
  }, [done]);

  // press/release from controller buttons and touch
  const press = (key: string) => {
    if (Date.now() - openedAt.current < INPUT_GRACE_MS) return; // held since before the screen opened
    if (doneRef.current) return leaveBreakScreen(true, "press after the countdown"); // countdown over: any press continues
    held.current.add(key);
    if (holdSince.current === null) holdSince.current = Date.now();
  };
  const release = (key: string) => {
    held.current.delete(key);
    if (held.current.size === 0) {
      holdSince.current = null;
      setProgress(0);
    }
  };

  useEffect(() => {
    const onInput = (...args: any[]) => {
      // (controller, button, pressed) on SteamOS 3.9.5; tolerate an array of {nA, bS} too
      const events: [number, boolean][] = Array.isArray(args[0])
        ? args[0].map((e: any) => [e?.nA ?? e?.eAction, !!(e?.bS ?? e?.bState)])
        : [[args[1], !!args[2]]];
      for (const [button, pressed] of events) (pressed ? press : release)(`button-${button}`);
    };
    const registration = (window as any).SteamClient?.Input?.RegisterForControllerInputMessages?.(onInput);
    const hold = setInterval(() => {
      if (holdSince.current === null || doneRef.current) return;
      const p = (Date.now() - holdSince.current) / HOLD_MS;
      if (p >= 1) leaveBreakScreen(false, "held a button or touch");
      else setProgress(p);
    }, 50);
    return () => {
      registration?.unregister?.();
      clearInterval(hold);
    };
  }, []);

  const remaining = endAt === null ? null : endAt - now;
  const text = { color: "#f2f5f8", textShadow: "0 2px 12px rgba(0,0,0,0.45)", fontFamily: "inherit" };

  const page = (
    <Focusable
      // Take the controller focus and swallow A and B: the page itself decides when to leave
      // (holding a button, or a press after the countdown).
      autoFocus
      {...({ navRef } as object)}
      onActivate={() => {}}
      onCancel={(e: CustomEvent) => {
        e.preventDefault?.();
        e.stopPropagation?.();
        press("cancel");
        release("cancel");
      }}
      onGamepadDirection={(e: any) => {
        e.preventDefault?.(); // stay here: no moving to the header or footer
        e.stopPropagation?.();
      }}
      onGamepadBlur={keepFocus}
      onButtonDown={(e: any) => {
        const button = e?.detail?.button;
        const menu = button === GamepadButton.STEAM_GUIDE ? 1 : button === GamepadButton.STEAM_QUICK_MENU ? 2 : 0;
        if (menu) (window as any).SteamUIStore?.WindowStore?.SteamUIWindows?.[0]?.MenuStore?.ToggleSideMenu?.(menu);
      }}
      noFocusRing
      onPointerDown={() => press("touch")}
      onPointerUp={() => release("touch")}
      onPointerCancel={() => release("touch")}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 100000,
        background,
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        gap: "18px",
        padding: "40px",
        boxSizing: "border-box",
        userSelect: "none",
      }}
    >
      {done ? (
        <>
          <div style={{ fontSize: "44px", lineHeight: 1 }}>🌱</div>
          <div style={{ ...text, fontSize: "64px", fontWeight: 300 }}>Welcome back</div>
          <div style={{ ...text, fontSize: "18px", opacity: 0.85 }}>Press any button to continue</div>
        </>
      ) : (
        <>
          <div style={{ ...text, fontSize: "30px", fontWeight: 600, letterSpacing: "0.5px" }}>🌱 Go touch grass</div>
          <div style={{ ...text, fontSize: "96px", fontWeight: 200, fontVariantNumeric: "tabular-nums", lineHeight: 1 }}>
            {remaining === null ? "" : mmss(remaining)}
          </div>
          <div style={{ ...text, fontSize: "20px", maxWidth: "620px", minHeight: "56px", textAlign: "center", lineHeight: 1.4 }}>
            {tip && <>{tip.icon}&nbsp; {tip.text}</>}
          </div>
          <div style={{ marginTop: "28px", width: "320px", height: "6px", borderRadius: "3px", background: "rgba(255,255,255,0.14)" }}>
            <div
              style={{
                width: `${Math.round(progress * 100)}%`,
                height: "100%",
                borderRadius: "3px",
                background: "rgba(255,255,255,0.85)",
              }}
            />
          </div>
          {showHint && <div style={{ ...text, fontSize: "14px", opacity: 0.6 }}>Hold any button to end the break early</div>}
        </>
      )}
    </Focusable>
  );

  return <div ref={anchor}>{portalTarget && createPortal(page, portalTarget)}</div>;
}
