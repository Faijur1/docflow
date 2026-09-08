import type { Config } from "tailwindcss";

/**
 * A deliberately restrained palette. This is a legal consent interface, so it
 * should read like a bank or a government service: high contrast, few colours,
 * no decoration competing with the text the employee must actually read.
 */
const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: {
          DEFAULT: "#14181f",
          muted: "#4a5462",
          faint: "#6b7684",
        },
        line: "#dfe3e8",
        surface: "#ffffff",
        canvas: "#f4f6f8",
        accent: {
          DEFAULT: "#1a4fa0",
          hover: "#153f80",
          soft: "#eaf0fa",
        },
        danger: { DEFAULT: "#a4262c", soft: "#fdf2f2" },
        success: { DEFAULT: "#1a6b45", soft: "#eef7f2" },
        warning: { DEFAULT: "#8a5a00", soft: "#fdf6e8" },
      },
      fontFamily: {
        // System stack only. Loading a webfont would tell a third party that a
        // specific person opened a consent page.
        sans: [
          "-apple-system", "BlinkMacSystemFont", "Segoe UI", "Roboto",
          "Helvetica Neue", "Arial", "sans-serif",
        ],
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "Consolas", "monospace"],
      },
      maxWidth: { readable: "42rem" },
    },
  },
  plugins: [],
};
export default config;
