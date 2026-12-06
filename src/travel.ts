/**
 * src/travel.ts — when breaks get travel tips (no tips that need a room, going outside or space to move).
 *
 * Automatic means: airplane mode is on (if that switch is on: people also use airplane mode at home, to
 * save battery or stop downloads), or the device is on a network the user marked as a travel network
 * (e.g. their phone's hotspot — trains, buses and cars can't be detected otherwise).
 *
 * Steam reports airplane mode through SteamClient.System.RegisterForAirplaneModeChanges: the callback
 * fires right away with the current state ({ bEnabled }) and again on every change (verified on
 * SteamOS 3.9.5). We only listen; never call SetAirplaneMode.
 */
import { useEffect, useState } from "react";
import type { Settings } from "./backend";

let airplaneMode = false;
const listeners = new Set<(on: boolean) => void>();

/** Start following airplane mode (call once when the plugin loads); returns the stop function. */
export function watchAirplaneMode(): () => void {
  const registration = (window as any).SteamClient?.System?.RegisterForAirplaneModeChanges?.(
    (change: { bEnabled?: boolean }) => {
      airplaneMode = !!change?.bEnabled;
      for (const listener of listeners) listener(airplaneMode);
    },
  );
  return () => registration?.unregister?.();
}

export function isAirplaneMode(): boolean {
  return airplaneMode;
}

/** Airplane mode as React state (for the panel's "on now" note). */
export function useAirplaneMode(): boolean {
  const [on, setOn] = useState(airplaneMode);
  useEffect(() => {
    listeners.add(setOn);
    setOn(airplaneMode);
    return () => void listeners.delete(setOn);
  }, []);
  return on;
}

/** Whether breaks get travel tips now, on `network` (from getNetwork). */
export function travelTips(
  settings: Pick<Settings, "travel_mode" | "travel_airplane" | "travel_networks">,
  network: string | null,
  airplane: boolean = airplaneMode,
): boolean {
  if (settings.travel_mode === "always") return true;
  if (settings.travel_mode === "off") return false;
  return (settings.travel_airplane && airplane) || (network !== null && settings.travel_networks.includes(network));
}
