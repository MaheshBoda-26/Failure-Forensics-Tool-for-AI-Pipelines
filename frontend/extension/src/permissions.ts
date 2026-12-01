/**
 * Optional host access, requested for one workspace at a time.
 *
 * The manifest declares optional patterns rather than granted ones, so an
 * install has no access to any server until the user clicks Connect. `request`
 * must run from that click: Chrome rejects a permission prompt that is not tied
 * to a user gesture.
 */

import { workspaceHostPattern } from "../../src/lib/chatWorkspace";

export async function requestOriginPermission(origin: string): Promise<boolean> {
  if (typeof chrome === "undefined" || !chrome.permissions) return false;
  try {
    return await chrome.permissions.request({ origins: [workspaceHostPattern(origin)] });
  } catch {
    return false;
  }
}

export async function hasOriginPermission(origin: string): Promise<boolean> {
  if (typeof chrome === "undefined" || !chrome.permissions) return false;
  try {
    return await chrome.permissions.contains({ origins: [workspaceHostPattern(origin)] });
  } catch {
    return false;
  }
}

export async function removeOriginPermission(origin: string): Promise<void> {
  if (typeof chrome === "undefined" || !chrome.permissions) return;
  try {
    await chrome.permissions.remove({ origins: [workspaceHostPattern(origin)] });
  } catch {
    // A grant that is already gone is the desired end state.
  }
}
