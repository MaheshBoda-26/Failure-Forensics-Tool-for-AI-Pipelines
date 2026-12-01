/**
 * Extension storage, split by sensitivity.
 *
 * The workspace key lives in `chrome.storage.session`, which Chrome restricts to
 * trusted extension contexts and clears when the browser closes. The origin and
 * the panel's own choices are nonsecret and live in `chrome.storage.local`.
 *
 * A credential is stored *with* the origin it belongs to and is only returned
 * for that exact origin, so switching workspaces can never send one workspace's
 * key to another.
 */

import type { ChatSource } from "../../src/lib/chatReview";

export const ORIGIN_KEY = "workspace-origin";
/** Key *name*, not the credential. */
export const CREDENTIAL_KEY = "workspace-credential"; // pragma: allowlist secret
export const PREFERENCES_KEY = "panel-preferences";

export interface PanelPreferences {
  source: ChatSource;
  samePrompt: boolean;
}

interface StoredCredential {
  origin: string;
  apiKey: string;
}

const DEFAULT_PREFERENCES: PanelPreferences = { source: "chatgpt", samePrompt: true };

function localArea(): chrome.storage.StorageArea | null {
  return typeof chrome !== "undefined" && chrome.storage ? chrome.storage.local : null;
}

function sessionArea(): chrome.storage.StorageArea | null {
  return typeof chrome !== "undefined" && chrome.storage ? chrome.storage.session : null;
}

export async function loadPreferences(): Promise<PanelPreferences> {
  const area = localArea();
  if (!area) return DEFAULT_PREFERENCES;
  const stored = await area.get(PREFERENCES_KEY);
  const value = stored[PREFERENCES_KEY] as Partial<PanelPreferences> | undefined;
  if (!value) return DEFAULT_PREFERENCES;
  return {
    source: value.source ?? DEFAULT_PREFERENCES.source,
    samePrompt: value.samePrompt ?? DEFAULT_PREFERENCES.samePrompt,
  };
}

export async function savePreferences(preferences: PanelPreferences): Promise<void> {
  await localArea()?.set({ [PREFERENCES_KEY]: preferences });
}

export async function loadOrigin(): Promise<string | null> {
  const area = localArea();
  if (!area) return null;
  const stored = await area.get(ORIGIN_KEY);
  const value = stored[ORIGIN_KEY];
  return typeof value === "string" && value ? value : null;
}

export async function saveOrigin(origin: string | null): Promise<void> {
  const area = localArea();
  if (!area) return;
  if (origin) await area.set({ [ORIGIN_KEY]: origin });
  else await area.remove(ORIGIN_KEY);
}

export async function loadCredential(origin: string): Promise<string | null> {
  const area = sessionArea();
  if (!area) return null;
  const stored = await area.get(CREDENTIAL_KEY);
  const value = stored[CREDENTIAL_KEY] as StoredCredential | undefined;
  if (!value || value.origin !== origin || !value.apiKey) return null;
  return value.apiKey;
}

export async function saveCredential(origin: string, apiKey: string): Promise<void> {
  await sessionArea()?.set({ [CREDENTIAL_KEY]: { origin, apiKey } satisfies StoredCredential });
}

export async function clearCredential(): Promise<void> {
  await sessionArea()?.remove(CREDENTIAL_KEY);
}
