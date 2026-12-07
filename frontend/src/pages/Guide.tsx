import { Link } from "react-router-dom";
import { useFilters } from "../filters";

/**
 * "Start here": the recommended order of work, walked through one real question on the seeded data.
 * Numbers quoted are from the seeded dataset (seed 42, 20,000 users); the linked pages show them live.
 */
interface Step {
  title: string;
  page: { to: string; label: string };
  why: string;
  look: string[];
  found: string;
}

const STEPS: Step[] = [
  {
    title: "Check the data can be trusted",
    page: { to: "/quality", label: "Data quality & privacy" },
    why: "Every later number inherits the data's problems. Two minutes here saves a wrong decision later.",
    look: ["Ingestion health: accepted share, duplicates, late events",
           "Data quality: any check marked Warning or Fail, and which dates it names"],
    found: "11 of 13 checks pass. One warning is expected: personal data was stripped at ingestion, as designed. The other matters: desktop add-to-cart dropped to zero on 20–22 Sept, a tracking outage, so funnel numbers for those days are understated.",
  },
  {
    title: "Find where users drop out",
    page: { to: "/funnels", label: "Conversion funnels" },
    why: "The overview says what moved; the funnel says where. Choose steps, a window, then break down by device or channel.",
    look: ["The step with the largest drop-off rate", "Whether the drop differs by device or channel"],
    found: "Last 60 days: 13,618 product viewers, 29.9% add to cart, 62.4% of those start checkout, and only 60.0% of those buy. Two in five checkouts are abandoned.",
  },
  {
    title: "Size the test before you run it",
    page: { to: "/experiments", label: "Experiments, power calculator" },
    why: "A test too small to detect a realistic effect wastes the traffic and usually ends in an argument.",
    look: ["Baseline rate from the funnel, smallest lift worth shipping, users per arm"],
    found: "At a 60.8% baseline, detecting an 8% relative lift needs about 1,540 users per arm; a 5% lift needs about 3,990 per arm.",
  },
  {
    title: "Rehearse the outcome",
    page: { to: "/simulation", label: "Simulation lab" },
    why: "Simulate the planned test with a known effect to see how often it would succeed, and what checking results early does to false positives.",
    look: ["Detection rate at your sample size", "False-positive rate if you peek daily"],
    found: "Checking a test 20 times instead of once raises false positives from 5% to about 25%. Agree the end date in advance.",
  },
  {
    title: "Read the result, validity first",
    page: { to: "/experiments/checkout_redesign_v2", label: "Checkout redesign v2" },
    why: "A result is only worth reading if users were split as planned and exposures were logged correctly.",
    look: ["Sample ratio check and exposure integrity", "Primary metric with its 95% interval", "Guardrails, then the recommendation and its reasons"],
    found: "The split is clean (1,581 vs 1,576, p = 0.93; no mismatched exposures). Purchase conversion rose 4.4%, but the interval runs from −1.1% to +10.2% (p = 0.12).",
  },
  {
    title: "Decide, and say what the test could not see",
    page: { to: "/experiments", label: "Experiments" },
    why: "“Not significant” is not “no effect”. The tool reports the smallest effect this sample could have detected.",
    look: ["Detectable effect size versus the lift you care about"],
    found: "Effects under about 7.9% could not be detected. The redesign may still help. Rerun it at about 4,000 users per arm, aiming to detect a 5% lift, rather than shipping it or dropping it.",
  },
];

export default function Guide() {
  const { meta } = useFilters();
  const last = STEPS.length - 1;
  return (
    <div className="max-w-[1240px]">
      <header className="relative mb-14 overflow-hidden rounded-panel border border-hair bg-surface px-7 pb-10 pt-9 sm:px-12 sm:pt-12">
        <Dial />
        <span className="inline-flex items-center gap-2 rounded-full border border-hair bg-raised px-3 py-1 text-xs text-ink2">
          <span className="h-1.5 w-1.5 rounded-full bg-accent" aria-hidden />Start here
        </span>
        <h1 className="relative mt-6 max-w-[14ch] text-[44px] font-semibold leading-[1.02] tracking-[-0.03em] text-ink sm:text-[68px]">
          Should we ship the new checkout?
        </h1>
        <p className="relative mt-6 max-w-[56ch] text-[15px] leading-relaxed text-ink2">
          The order of work that gets from a hunch to a decision you can defend, shown on one real question from
          Lumen Market's data. Each step opens the page that does it.
        </p>
        <div className="relative mt-8 flex flex-wrap items-center gap-3">
          <Link to="/quality" className="btn-primary">Begin with data quality</Link>
          <Link to="/experiments/checkout_redesign_v2" className="btn">See the experiment</Link>
        </div>
        <dl className="relative mt-12 grid gap-8 border-t border-hair pt-8 sm:grid-cols-3">
          {FIGURES.map((f) => (
            <div key={f.label}>
              <dt className="sr-only">{f.label}</dt>
              <dd className="text-[40px] font-semibold leading-none tracking-tight text-accent">{f.value}</dd>
              <dd className="mt-2 max-w-[26ch] text-sm text-ink2">{f.label}</dd>
            </div>
          ))}
        </dl>
        {meta && <p className="relative mt-8 font-data text-xs tabular text-ink2">Data loaded: {meta.data_start} to {meta.data_end}</p>}
      </header>

      <h2 className="mb-6 text-[28px] font-semibold leading-tight text-ink sm:text-[34px]">Six steps, in this order</h2>
      <ol className="grid gap-4 md:grid-cols-2">
        {STEPS.map((s, i) => {
          const hero = i === last;
          return (
            <li key={s.title}
                className={`flex flex-col rounded-panel p-6 ${hero ? "bg-accent text-accent-ink shadow-glow md:col-span-2" : "border border-hair bg-surface"}`}>
              <div className="flex items-start justify-between gap-4">
                <span className={`text-[34px] font-semibold leading-none tabular ${hero ? "text-accent-ink" : "text-accent"}`}>
                  {String(i + 1).padStart(2, "0")}
                </span>
                <Link to={s.page.to}
                      className={`rounded-full px-3.5 py-1.5 text-xs font-semibold transition-colors ${
                        hero ? "bg-accent-ink text-accent hover:bg-black" : "bg-raised text-ink hover:bg-accent hover:text-accent-ink"}`}>
                  Open {s.page.label}
                </Link>
              </div>
              <h3 className={`mt-5 text-xl font-semibold ${hero ? "text-accent-ink" : "text-ink"}`}>{s.title}</h3>
              <p className={`mt-2 max-w-[70ch] text-sm leading-relaxed ${hero ? "text-accent-ink/80" : "text-ink2"}`}>{s.why}</p>
              <ul className={`mt-4 space-y-1.5 text-sm ${hero ? "text-accent-ink" : "text-ink"}`}>
                {s.look.map((l) => (
                  <li key={l} className="flex gap-2.5">
                    <span className={`mt-[8px] h-1.5 w-1.5 shrink-0 rounded-full ${hero ? "bg-accent-ink" : "bg-accent"}`} aria-hidden />{l}
                  </li>
                ))}
              </ul>
              <div className={`mt-5 rounded-control px-4 py-3 ${hero ? "bg-accent-ink/10" : "bg-raised"}`}>
                <p className={`text-xs font-semibold ${hero ? "text-accent-ink" : "text-accent"}`}>In the checkout case</p>
                <p className={`mt-1 text-sm leading-relaxed ${hero ? "text-accent-ink" : "text-ink"}`}>{s.found}</p>
              </div>
            </li>
          );
        })}
      </ol>

      <h2 className="mb-6 mt-14 text-[28px] font-semibold leading-tight text-ink sm:text-[34px]">Habits that keep it fast</h2>
      <section className="grid gap-4 md:grid-cols-3">
        <Habit title="Every morning" time="2 min" body="Ingestion health and the overview. Anything unusual in volume shows up there first." />
        <Habit title="Every week" time="10 min" body="Cohort retention for the newest complete cohort, and the segments page for movement between lifecycle stages." />
        <Habit title="Every experiment" time="15 min" body="Power calculator before launch, no decisions before the planned end date, validity checks before results." />
      </section>
    </div>
  );
}

const FIGURES = [
  { value: "2 in 5", label: "shoppers who start checkout leave without buying" },
  { value: "+4.4%", label: "lift the redesign showed, not yet distinguishable from zero" },
  { value: "7.9%", label: "smallest lift the first test could reliably detect" },
];

function Habit({ title, body, time }: { title: string; body: string; time: string }) {
  return (
    <div className="rounded-panel border border-hair bg-surface p-6">
      <div className="flex items-baseline justify-between">
        <h3 className="text-lg font-semibold text-ink">{title}</h3>
        <span className="rounded-full bg-raised px-2.5 py-0.5 text-xs text-ink2">{time}</span>
      </div>
      <p className="mt-2 text-sm leading-relaxed text-ink2">{body}</p>
    </div>
  );
}

/** The light-meter dial from the brand mark, scaled up as the hero's backdrop. */
function Dial() {
  return (
    <svg viewBox="0 0 400 240" className="pointer-events-none absolute -right-10 top-6 hidden h-[320px] w-[530px] lg:block" aria-hidden>
      {Array.from({ length: 31 }, (_, i) => {
        const a = Math.PI * (1 + i / 30);
        const r1 = i % 5 === 0 ? 150 : 160, r2 = 172;
        return <line key={i} x1={200 + r1 * Math.cos(a)} y1={220 + r1 * Math.sin(a)} x2={200 + r2 * Math.cos(a)} y2={220 + r2 * Math.sin(a)}
                     stroke="#333" strokeWidth={i % 5 === 0 ? 2.5 : 1.5} strokeLinecap="round" />;
      })}
      <path d="M60 220a140 140 0 0 1 280 0" fill="none" stroke="#262626" strokeWidth="18" strokeLinecap="round" />
      <path d="M60 220a140 140 0 0 1 207-123" fill="none" stroke="#ff7a2e" strokeWidth="18" strokeLinecap="round" />
      <line x1="200" y1="220" x2="275" y2="112" stroke="#f4f4f4" strokeWidth="5" strokeLinecap="round" />
      <circle cx="200" cy="220" r="12" fill="#f4f4f4" />
    </svg>
  );
}
