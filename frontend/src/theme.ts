// Chart tokens for the dark theme. Categorical slots are the validated palette's dark steps, re-ordered so the
// brand orange leads; this order passes every gate on the #1e1e1e card surface (validate_palette.js --mode dark:
// worst adjacent CVD ΔE 10.1, normal-vision ΔE 19.4, all ≥ 3:1). Always assigned in this fixed order.
export const SERIES = ["#e76624", "#338ced", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"];

// Sequential orange ramp for magnitude on a dark surface: dark (near zero) → bright (high).
export const SEQ = ["#3a2416", "#552c15", "#6f3415", "#8a3c14", "#a94a19", "#c8581f", "#e76624", "#ef7b3c", "#f79053",
                    "#ffa56b", "#ffb686", "#ffc8a2", "#ffd9bd"];

export const STATUS = { good: "#0aac23", warning: "#fbb315", serious: "#f18a59", critical: "#dc3c3d" } as const;

export const INK = { primary: "#f4f4f4", secondary: "#a1a1a1", grid: "#2c2c2c", axis: "#4d4d4d", surface: "#1c1c1c" };

/** Neutral for a comparison series (previous period, reference lines). */
export const MUTED = "#6b6b6b";

/** Stable colour per entity: the same channel keeps the same colour when filters change the set. */
export function colorFor(key: string, domain: string[]): string {
  const i = domain.indexOf(key);
  return i >= 0 && i < SERIES.length ? SERIES[i] : MUTED;
}

export function seqColor(t: number): string {
  if (t == null || Number.isNaN(t)) return "#262626";
  const i = Math.max(0, Math.min(SEQ.length - 1, Math.round(t * (SEQ.length - 1))));
  return SEQ[i];
}

/** Text colour that stays readable on a SEQ cell at position t. */
export function seqInk(t: number): string {
  return t > 0.55 ? "#141414" : "#f4f4f4";
}

export const axisProps = {
  stroke: INK.axis,
  tick: { fill: INK.secondary, fontSize: 11, fontFamily: '"IBM Plex Sans", system-ui, sans-serif' },
  tickLine: false,
} as const;
