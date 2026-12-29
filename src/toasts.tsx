/**
 * src/toasts.tsx — this plugin's Steam toasts: one line of text each (Steam cuts longer text off), with a
 * sound only when wanted.
 */
import { toaster } from "@decky/api";
import type { ToastData } from "@decky/api";
import type { ReactNode } from "react";

export const TOAST_MS = 8000;
/** Fits an icon into the toast's logo box. */
export const iconStyle = { width: "100%", height: "100%", padding: "8px", boxSizing: "border-box" as const };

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
export function installSilentToasts(): () => void {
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

/** Show a toast; `body` must fit one line (276 px in Steam's toast font). */
export function showToast(t: { title: string; body: string; logo: ReactNode; sound: boolean; duration?: number }) {
  const toast: ToastData & { [SILENT_FLAG]: boolean } = {
    title: t.title,
    body: t.body,
    logo: t.logo,
    duration: t.duration ?? TOAST_MS,
    playSound: t.sound,
    showToast: true,
    [SILENT_FLAG]: !t.sound,
  };
  try {
    toaster.toast(toast);
  } catch (error) {
    console.error("Go Touch Grass: toast failed", error);
  }
}
