import { useEffect, useState } from "react";
import { NavLink, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { useFilters } from "./filters";
import Overview from "./pages/Overview";
import Ingestion from "./pages/Ingestion";
import Activity from "./pages/Activity";
import Funnels from "./pages/Funnels";
import Cohorts from "./pages/Cohorts";
import Segments from "./pages/Segments";
import Revenue from "./pages/Revenue";
import Features from "./pages/Features";
import Experiments from "./pages/Experiments";
import ExperimentDetail from "./pages/ExperimentDetail";
import Simulation from "./pages/Simulation";
import Quality from "./pages/Quality";
import Churn from "./pages/Churn";
import DemoStore from "./pages/DemoStore";
import Guide from "./pages/Guide";
import Live from "./pages/Live";
import Architecture from "./pages/Architecture";

const NAV: { group: string; items: { to: string; label: string }[] }[] = [
  { group: "Get started", items: [{ to: "/guide", label: "Start here" }] },
  { group: "Business", items: [
    { to: "/overview", label: "Executive overview" }, { to: "/activity", label: "User activity" },
    { to: "/funnels", label: "Conversion funnels" }, { to: "/cohorts", label: "Cohort retention" },
    { to: "/segments", label: "Customer segments" }, { to: "/revenue", label: "Revenue" },
    { to: "/features", label: "Feature adoption" },
  ] },
  { group: "Experimentation", items: [
    { to: "/experiments", label: "Experiments" }, { to: "/simulation", label: "Simulation lab" },
  ] },
  { group: "Data platform", items: [
    { to: "/ingestion", label: "Ingestion health" }, { to: "/quality", label: "Data quality & privacy" },
    { to: "/live", label: "Live pipeline" }, { to: "/churn", label: "Churn model" }, { to: "/demo", label: "SDK demo store" },
    { to: "/architecture", label: "Architecture" },
  ] },
];

/** Demo mode (?demo=1): four focused screens, in presentation order. ?demo=0 returns to the full navigation. */
const DEMO_NAV = [{ group: "Demo tour", items: [
  { to: "/guide", label: "1. The question" },
  { to: "/experiments/checkout_redesign_v2", label: "2. The decision" },
  { to: "/live", label: "3. Live pipeline" },
  { to: "/architecture", label: "4. Architecture" },
] }];

function useDemoMode(): [boolean, (on: boolean) => void] {
  const { search } = useLocation();
  const flag = new URLSearchParams(search).get("demo");
  if (flag === "1") localStorage.setItem("lumen-demo", "1");
  if (flag === "0") localStorage.removeItem("lumen-demo");
  const [on, setOn] = useState(localStorage.getItem("lumen-demo") === "1");
  useEffect(() => { if (flag === "1") setOn(true); if (flag === "0") setOn(false); }, [flag]);
  const set = (v: boolean) => { if (v) localStorage.setItem("lumen-demo", "1"); else localStorage.removeItem("lumen-demo"); setOn(v); };
  return [on, set];
}

/** Brand mark: a light meter's dial in the accent orange. */
function Mark({ size = 36 }: { size?: number }) {
  return (
    <svg viewBox="0 0 32 32" width={size} height={size} aria-hidden>
      <rect width="32" height="32" rx="10" fill="#ff7a2e" />
      <path d="M8 21a8 8 0 0 1 16 0" fill="none" stroke="#160b04" strokeOpacity="0.25" strokeWidth="2.6" strokeLinecap="round" />
      <path d="M8 21a8 8 0 0 1 12-6.9" fill="none" stroke="#160b04" strokeWidth="2.6" strokeLinecap="round" />
      <path d="M16 21l4.5-6" stroke="#160b04" strokeWidth="2" strokeLinecap="round" />
      <circle cx="16" cy="21" r="2.2" fill="#160b04" />
    </svg>
  );
}

function Rail({ onNavigate }: { onNavigate?: () => void }) {
  const { meta } = useFilters();
  const [demo, setDemo] = useDemoMode();
  const nav = demo ? DEMO_NAV : NAV;
  return (
    <div className="flex h-full flex-col border-r border-hair bg-[#161616]">
      <div className="flex items-center gap-3 px-5 py-5">
        <Mark />
        <div className="leading-tight">
          <p className="text-[17px] font-semibold text-ink">Lumen</p>
          <p className="text-xs text-ink2">Lumen Market analytics</p>
        </div>
      </div>
      <nav className="no-scrollbar flex-1 overflow-y-auto px-3 pb-3" aria-label="Main">
        {nav.map((g) => (
          <div key={g.group} className="mb-3">
            <p className="px-3 pb-1 text-[11px] font-medium text-ink2/70">{g.group}</p>
            {g.items.map((i) => (
              <NavLink key={i.to} to={i.to} onClick={onNavigate}
                       className={({ isActive }) => `flex items-center rounded-full px-3.5 py-[6px] text-[13.5px] transition-colors ${
                         isActive ? "bg-accent font-semibold text-accent-ink shadow-glow" : "text-ink2 hover:bg-raised hover:text-ink"}`}>
                {i.label}
              </NavLink>
            ))}
          </div>
        ))}
        <button onClick={() => setDemo(!demo)} className="mt-1 px-3 text-left text-xs text-ink2/70 hover:text-accent">
          {demo ? "Show all pages" : "Switch to demo tour"}
        </button>
      </nav>
      <div className="mx-3 mb-3 flex items-center gap-2.5 rounded-control bg-raised px-3 py-2.5 text-xs">
        <span className={`h-2 w-2 shrink-0 rounded-full ${meta ? "bg-good shadow-[0_0_8px_rgba(10,172,35,0.9)]" : "animate-pulse bg-warning"}`} aria-hidden />
        {meta ? (
          <span className="min-w-0">
            <span className="block text-ink">API connected</span>
            <span className="block font-data tabular text-ink2">{meta.data_start} to {meta.data_end}</span>
          </span>
        ) : <span className="text-ink">Connecting to the API</span>}
      </div>
    </div>
  );
}

export default function App() {
  const [open, setOpen] = useState(false);
  const { pathname } = useLocation();
  useEffect(() => { setOpen(false); window.scrollTo(0, 0); }, [pathname]);
  return (
    <div className="min-h-full">
      {/* Fixed rail: stays put while the page scrolls. */}
      <aside className="fixed inset-y-0 left-0 z-40 hidden w-64 lg:block"><Rail /></aside>
      {open && (
        <div className="fixed inset-0 z-50 lg:hidden" role="dialog" aria-modal="true" aria-label="Navigation">
          <button className="absolute inset-0 bg-black/60" aria-label="Close navigation" onClick={() => setOpen(false)} />
          <div className="relative h-full w-72 shadow-pop"><Rail onNavigate={() => setOpen(false)} /></div>
        </div>
      )}
      <div className="min-w-0 lg:pl-64">
        <header className="sticky top-0 z-40 flex items-center gap-3 border-b border-hair bg-plane/90 px-4 py-3 backdrop-blur lg:hidden">
          <button className="rounded-full p-2 text-ink hover:bg-raised" onClick={() => setOpen(true)} aria-label="Open navigation">
            <svg viewBox="0 0 20 20" className="h-5 w-5" aria-hidden><path d="M3 5h14M3 10h14M3 15h14" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /></svg>
          </button>
          <Mark size={28} /><span className="font-semibold text-ink">Lumen</span>
        </header>
        <main className="mx-auto max-w-[1480px] px-5 py-8 sm:px-8 lg:px-12">
        <Routes>
          <Route path="/" element={<Navigate to="/guide" replace />} />
          <Route path="/guide" element={<Guide />} />
          <Route path="/overview" element={<Overview />} />
          <Route path="/activity" element={<Activity />} />
          <Route path="/funnels" element={<Funnels />} />
          <Route path="/cohorts" element={<Cohorts />} />
          <Route path="/segments" element={<Segments />} />
          <Route path="/revenue" element={<Revenue />} />
          <Route path="/features" element={<Features />} />
          <Route path="/experiments" element={<Experiments />} />
          <Route path="/experiments/:id" element={<ExperimentDetail />} />
          <Route path="/simulation" element={<Simulation />} />
          <Route path="/ingestion" element={<Ingestion />} />
          <Route path="/quality" element={<Quality />} />
          <Route path="/churn" element={<Churn />} />
          <Route path="/demo" element={<DemoStore />} />
          <Route path="/live" element={<Live />} />
          <Route path="/architecture" element={<Architecture />} />
          <Route path="*" element={<NotFound />} />
        </Routes>
        </main>
      </div>
    </div>
  );
}

function NotFound() {
  return (
    <div className="py-20">
      <h1 className="text-[34px] font-semibold text-ink">This page does not exist</h1>
      <p className="mt-2 text-sm text-ink2">Check the address, or go back to the start.</p>
      <NavLink to="/guide" className="btn-primary mt-6">Go to Start here</NavLink>
    </div>
  );
}
