/** @type {import('tailwindcss').Config} */
// Dark studio theme: charcoal surfaces, one orange accent, bold geometric type.
// Chart colours live in src/theme.ts (validated dark palette).
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        plane: "#121212",      // page
        surface: "#1c1c1c",    // cards
        raised: "#262626",     // hover, segmented controls, insets
        ink: "#f4f4f4",        // primary text
        ink2: "#a1a1a1",       // secondary text (7:1 on surface)
        hair: "#2c2c2c",       // borders
        axis: "#4d4d4d",
        accent: { DEFAULT: "#ff7a2e", dark: "#ff9455", wash: "#2a1b12", ink: "#160b04" },
        good: "#0aac23", goodText: "#4cd964", warning: "#fbb315", serious: "#f18a59", critical: "#ef5350",
      },
      fontFamily: {
        sans: ["Poppins", "system-ui", '"Segoe UI"', "sans-serif"],
        display: ["Poppins", "system-ui", "sans-serif"],
        data: ['"IBM Plex Sans"', "system-ui", "sans-serif"],
      },
      borderRadius: { panel: "20px", control: "12px" },
      boxShadow: {
        panel: "0 1px 0 rgba(255,255,255,0.03) inset",
        pop: "0 24px 48px -16px rgba(0,0,0,0.7)",
        glow: "0 8px 24px -8px rgba(255,122,46,0.55)",
      },
    },
  },
  plugins: [],
};
