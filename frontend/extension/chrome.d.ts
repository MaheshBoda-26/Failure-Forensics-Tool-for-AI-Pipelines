/**
 * The slice of the Chrome extension API this extension actually uses.
 *
 * Hand-written on purpose: the manifest requests `sidePanel` and `storage`
 * only, and a full `@types/chrome` dependency would document hundreds of APIs
 * the panel must never call. Anything missing here is a compile error, which is
 * exactly the review this extension wants.
 */
declare namespace chrome {
  namespace action {
    function setTitle(details: { title: string }): Promise<void>;
  }

  namespace sidePanel {
    function setPanelBehavior(options: { openPanelOnActionClick: boolean }): Promise<void>;
  }

  namespace storage {
    interface StorageArea {
      get(keys?: string | string[] | null): Promise<Record<string, unknown>>;
      set(items: Record<string, unknown>): Promise<void>;
      remove(keys: string | string[]): Promise<void>;
    }
    /** Nonsecret preferences: the workspace origin and UI choices. */
    const local: StorageArea;
    /** Short-lived credential, restricted to trusted extension contexts. */
    const session: StorageArea;
  }

  namespace permissions {
    function request(permissions: { origins?: string[] }): Promise<boolean>;
    function contains(permissions: { origins?: string[] }): Promise<boolean>;
    function remove(permissions: { origins?: string[] }): Promise<boolean>;
  }
}
