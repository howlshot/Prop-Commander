import type { Config } from "tailwindcss";

export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        command: {
          ink: "#07080c",
          panel: "#10131b",
          panel2: "#171b25",
          line: "#2a3140",
          mint: "#b5ff3d",
          cyan: "#59d7ff",
          pink: "#ff4d97",
          amber: "#ffbd4a"
        }
      },
      boxShadow: {
        glow: "0 0 0 1px rgba(181, 255, 61, 0.22), 0 18px 60px rgba(0, 0, 0, 0.42)"
      }
    }
  },
  plugins: []
} satisfies Config;

