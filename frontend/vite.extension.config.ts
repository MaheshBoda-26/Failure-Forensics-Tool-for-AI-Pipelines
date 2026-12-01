import { fileURLToPath } from "node:url";

import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

/**
 * Build the Manifest V3 side panel.
 *
 * Separate config and output directory from the web app on purpose: the
 * extension must contain only extension-owned assets (manifest, service worker,
 * panel HTML, styles, scripts, icons) and never the SPA's static bundle or the
 * development server's client.
 */
const extensionRoot = fileURLToPath(new URL("./extension", import.meta.url));

export default defineConfig({
  root: extensionRoot,
  plugins: [react()],
  // `extension/public` holds the manifest and icons; Vite copies it verbatim.
  publicDir: fileURLToPath(new URL("./extension/public", import.meta.url)),
  build: {
    outDir: fileURLToPath(new URL("./dist-extension", import.meta.url)),
    emptyOutDir: true,
    target: "chrome116",
    sourcemap: false,
    rollupOptions: {
      input: {
        panel: fileURLToPath(new URL("./extension/panel.html", import.meta.url)),
        background: fileURLToPath(new URL("./extension/background.ts", import.meta.url)),
      },
      output: {
        entryFileNames: (chunk) =>
          chunk.name === "background" ? "background.js" : "assets/[name]-[hash].js",
        chunkFileNames: "assets/[name]-[hash].js",
        assetFileNames: "assets/[name]-[hash][extname]",
      },
    },
  },
});
