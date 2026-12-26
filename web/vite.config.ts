import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  // While developing, the page and the API run separately.
  server: { proxy: { "/v1": "http://127.0.0.1:8000" } },
  // Keep small fonts as files: the page's security rules refuse built-in ones.
  build: { assetsInlineLimit: 0 },
  test: { environment: "jsdom", setupFiles: "src/setup-tests.ts" },
});
