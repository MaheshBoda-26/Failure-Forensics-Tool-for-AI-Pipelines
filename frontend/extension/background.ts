/**
 * Toolbar behavior for the reply-check panel.
 *
 * `openPanelOnActionClick` is the documented way to make the toolbar button
 * open the side panel without an `activeTab` or content-script grant: the
 * extension never reads the page the user is looking at.
 */
chrome.sidePanel
  .setPanelBehavior({ openPanelOnActionClick: true })
  .catch((error: unknown) => {
    console.error("Could not register the side panel behavior", error);
  });

chrome.action.setTitle({ title: "Check a chatbot reply" }).catch(() => {
  // A missing title is cosmetic; the panel still opens from the toolbar.
});
