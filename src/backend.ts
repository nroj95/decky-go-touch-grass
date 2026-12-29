/**
 * src/backend.ts — types and calls shared by the panel and the break screen (see main.py).
 */
import { callable } from "@decky/api";

export type Repeat = "off" | "once" | "until_break";
export type EyeMode = "off" | "sometimes" | "regular";
export type Background = "night" | "sunset" | "forest" | "ocean" | "game" | "custom";
/** Travel tips: off, automatic (airplane mode or a marked travel network), or always. */
export type TravelMode = "off" | "auto" | "always";

export type Settings = {
  interval_min: number;
  break_min: number;
  repeat: Repeat;
  sound_break: boolean;
  eye_mode: EyeMode;
  eye_interval_min: number;
  sound_eye: boolean;
  sound_break_over: boolean;
  mute_others: boolean;
  background: Background;
  custom_image: string;
  no_break_screen_games: number[];
  travel_mode: TravelMode;
  travel_airplane: boolean;
  travel_networks: string[];
};

export type State = {
  main_due: number;
  eye_due: number | null;
  break_pending: boolean;
  last_break: number | null;
  away: boolean;
  screensaver_delay_sec: number | null;
  on_ac: boolean;
  screensaver_in_game: boolean | null;
  on_break_screen: boolean;
};

export type Reminder = { kind: "break" | "eye"; followup: boolean; break_min: number; sound: boolean };

export type SteamInfo = {
  screensaver_battery_sec: number | null;
  screensaver_ac_sec: number | null;
  screensaver_in_game: boolean | null;
};

export const getState = callable<[], { settings: Settings; state: State }>("get_state");
export const setSetting = callable<
  [key: keyof Settings, value: Settings[keyof Settings]],
  { settings: Settings; state: State }
>("set_setting");
export const setSteamInfo = callable<[info: SteamInfo], State>("set_steam_info");
export const snooze = callable<[minutes: number], State>("snooze");
export const testReminder = callable<[kind: "break" | "eye"], void>("test_reminder");
/** `how` (what opened the break screen / how it was left) is only for the backend's log. */
export const startBreak = callable<[how: string], State>("start_break");
export const endBreak = callable<[completed: boolean, how: string], State>("end_break");
export const setGameBreakScreen = callable<[appid: number, show: boolean], { settings: Settings; state: State }>(
  "set_game_break_screen",
);
export const getCustomImage = callable<[], string | null>("get_custom_image");
export const getImageFolder = callable<[appid: number], string>("get_image_folder");
/** The current network's name (Wi-Fi: normally the network's own name); null when offline. */
export const getNetwork = callable<[], string | null>("get_network");
export const setTravelNetwork = callable<[name: string, travel: boolean], { settings: Settings; state: State }>(
  "set_travel_network",
);
