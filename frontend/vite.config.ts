import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

// The graph libraries inject their CSS as <style> tags, which the page's CSP refuses
// with a console error each time. style.css already carries those rules, so the
// injection is dropped at build time.
function dropGraphStyleInjection(): Plugin {
  const libraries =
    /node_modules\/(force-graph|3d-force-graph|three-render-objects|float-tooltip)\//;
  return {
    name: "drop-graph-style-injection",
    transform(code, id) {
      if (!libraries.test(id) || !code.includes("styleInject(css_248z")) return;
      return {
        code: code.replace(/styleInject\(css_248z[^)]*\);?/g, ""),
        map: null,
      };
    },
  };
}

export default defineConfig({
  plugins: [react(), dropGraphStyleInjection()],
  base: "/",
  build: {
    outDir: "../src/mace/static",
    emptyOutDir: true,
    assetsDir: "assets-ui",
  },
});
