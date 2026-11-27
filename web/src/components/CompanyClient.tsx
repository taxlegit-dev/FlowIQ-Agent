"use client";
/* A company: Action Hub, Impact report, Overview, one page per business area, Data, Activity and Settings.
   There is no findings stage on screen: FlowIQ's review keeps the real issues, clears false alarms with a recorded reason, and
   anything it was not sure about arrives as a "Check first" action. Every count is the actionable items after that review and
   de-duplication (items the owner dismissed are left out). */
import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { view, type Result } from "@/app/(app)/actions";
import { SECTIONS, baseSection, useShell } from "./shell/Shell";
import { ACTIVE, GROUPS, UC_SHORT, type Workspace } from "./company/model";
import { Hero, Hub, TopBar, hubStage, live } from "./company/Hub";
import { ActionDrawer, type Props } from "./company/parts";
import { ImpactView } from "./company/Impact";
import { OverviewView } from "./company/Overview";
import { ActivityView, AreaView, DataView, SettingsView, areaSubs } from "./company/Pages";

/* ------------------------------------------------------------------ data: one trip to the PC per company, kept while the tab is open */
const CACHE = new Map<string, { key: string; data: Workspace; at: number }>();

function useWorkspace(companyId: string, on: boolean, key: string) {
  const hit = CACHE.get(companyId);
  const [data, setData] = useState<Workspace | undefined>(hit?.data);
  const [at, setAt] = useState<number>(hit?.at ?? 0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const load = useCallback(async () => {
    setLoading(true); setError("");
    const r = (await view(companyId, "workspace")) as Result<Workspace>;
    setLoading(false);
    if (r.ok) { CACHE.set(companyId, { key, data: r.data, at: Date.now() }); setData(r.data); setAt(Date.now()); } else setError(r.error);
  }, [companyId, key]);
  useEffect(() => {
    if (!on) return;
    const c = CACHE.get(companyId);
    if (c && c.key === key) { setData(c.data); setAt(c.at); return; }
    void load();
  }, [on, companyId, key, load]);
  return { data, at, loading, error, reload: load };
}

/* ------------------------------------------------------------------ page */
export function CompanyClient(p: Props) {
  const router = useRouter();
  const { section, setSection, setCounts, setSubnav } = useShell();
  const active = p.jobs.find((j) => ACTIVE.includes(j.status));
  const lastDone = p.jobs.find((j) => j.status === "done");
  const ws = useWorkspace(p.company.id, p.company.has_agent, lastDone?.id ?? "none");
  const [open, setOpen] = useState<string | null>(null);
  const [hubSeg, setHubSeg] = useState<string>("");
  const [areaSeg, setAreaSeg] = useState<string>("");
  const [setTab, setSetTab] = useState<string>("usecases");

  const go = useCallback((k: string, seg?: string) => {
    const [s, sub] = k.split(/:(?=[a-z]+$)/);         // "settings:rules" -> settings, rules ("area:rec" stays whole)
    const key = k.startsWith("area:") ? k : s!;
    if (key === "settings" && sub) setSetTab(sub);
    if (key === "hub" && seg) setHubSeg(seg);
    setSection(key);
    window.history.replaceState(null, "", `${window.location.pathname}?tab=${key}`);
    window.scrollTo(0, 0);
  }, [setSection]);

  useEffect(() => {   // section from the address (?tab=) on first load; old links to removed tabs land on the nearest page
    const t = new URLSearchParams(window.location.search).get("tab") ?? "";
    const old: Record<string, string> = { findings: "hub", usecases: "settings", rules: "settings", reports: "settings", outcomes: "impact" };
    if (t in old) { if (t !== "findings" && t !== "outcomes") setSetTab(t); setSection(old[t]!); }
    else if (SECTIONS.some((s) => s.key === baseSection(t))) setSection(t);
    else setSection("hub");
  }, [p.company.id, setSection]);

  // Live: the page watches a tiny change counter (every send, reply, delivery status, decision and run step bumps it).
  // On a change the company's data is read again from the PC; on a run-status change the page's run list refreshes too.
  const seen = useRef<{ seq: number; job: string } | null>(null);
  const [seq, setSeq] = useState<number | null>(null);        // this company's change counter, as last seen
  const reload = ws.reload;
  useEffect(() => {
    let stop = false, timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      if (stop) return;
      if (document.visibilityState === "visible") {
        try {
          const r = await fetch(`/api/companies/${p.company.id}/live`, { cache: "no-store" });
          if (r.ok) {
            const x = (await r.json()) as { seq: number; job: { id: string; status: string } | null };
            const job = x.job ? `${x.job.id}:${x.job.status}` : "";
            const was = seen.current;
            seen.current = { seq: x.seq, job };
            setSeq(x.seq);
            if (was && x.seq !== was.seq && p.company.has_agent) void reload();
            if (was && job !== was.job) router.refresh();
          }
        } catch { /* offline for a moment: try again on the next tick */ }
      }
      timer = setTimeout(tick, 2500);
    };
    const onVis = () => { if (document.visibilityState === "visible") { clearTimeout(timer); void tick(); } };
    void tick();
    document.addEventListener("visibilitychange", onVis);
    return () => { stop = true; clearTimeout(timer); document.removeEventListener("visibilitychange", onVis); };
  }, [p.company.id, p.company.has_agent, reload, router]);

  const A = ws.data?.actions ?? [];
  const ucName = useCallback((uc: string) => p.useCases.find((u) => u.id === uc)?.name ?? uc, [p.useCases]);

  // Rail counts: the Action Hub shows what waits for approval; each area shows its open actions (dimmed at zero).
  const countKey = JSON.stringify([live(A).map((a) => [a.use_case, hubStage(a)]), (ws.data?.documents?.items ?? []).map((x) => [x.sha, x.status, x.rows_flagged])]);
  useEffect(() => {
    const L = live(A), c: Record<string, number> = { hub: L.filter((a) => hubStage(a) === "approve").length };
    GROUPS.forEach((g) => { c[`area:${g.key}`] = L.filter((a) => g.ucs.includes(a.use_case) && hubStage(a) !== "closed").length; });
    const docs = ws.data?.documents?.items ?? [];
    c.data = docs.filter((x) => x.status === "review" || x.rows_flagged > 0).length;     // files from the owner's folders to check
    setCounts(c);
    // each area's own checks (switched on, or still holding actions) with their open actions, shown under it in the rail
    setSubnav(Object.fromEntries(GROUPS.map((g) => [`area:${g.key}`, areaSubs(g, L, p.useCases).map((u) => ({ key: u, label: UC_SHORT[u] ?? ucName(u),
      n: L.filter((a) => a.use_case === u && hubStage(a) !== "closed").length }))])));
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [countKey, setCounts, setSubnav, p.useCases]);

  const [area, areaUc = ""] = section.startsWith("area:") ? section.slice(5).split("/") : [""];
  const title = (SECTIONS.find((s) => s.key === baseSection(section))?.label ?? "Action Hub") + (areaUc ? ` › ${UC_SHORT[areaUc] ?? ucName(areaUc)}` : "");
  const d = ws.data;
  const openA = open ? A.find((a) => a.finding_id === open) : undefined;
  const needsData = !["settings"].includes(section);
  return (
    <>
      <TopBar {...p} title={title} active={active} lastDone={lastDone} ws={ws} />
      {p.company.preview_only && <div className="notice warn"><span><b>Preview only.</b> Prepared actions are shown, but nothing can be approved or sent for this company.</span></div>}
      {!p.company.has_agent && <div className="notice warn"><span>No FlowIQ agent is connected for this company. Connect one on the <a href="/connections">Connections</a> page.</span></div>}
      {ws.error && <div className="notice bad"><span><b>Could not reach the PC.</b> {ws.error} The FlowIQ agent on the Tally PC must be running and online.</span></div>}
      {needsData && !d && ws.loading && <div className="empty">Reading this company from the FlowIQ agent on the PC…</div>}
      {d && section === "hub" && <>
        <Hero ws={d} active={active} lastDone={lastDone} onStage={(k) => (["impact", "overview", "data"].includes(k) ? go(k) : setHubSeg(k))} />
        <Hub A={d.actions} seg={hubSeg} setSeg={setHubSeg} ucName={ucName} open={setOpen} /></>}
      {d && section === "impact" && <ImpactView ws={d} companyId={p.company.id} ucName={ucName} open={setOpen} />}
      {d && section === "overview" && <OverviewView ws={d} ucName={ucName} open={setOpen} go={go} company={p.company.tally_name} />}
      {d && area && <AreaView key={area} k={area} sub={areaUc} setSub={(u) => go(`area:${area}${u ? "/" + u : ""}`)} ws={d} p={p} ucName={ucName} open={setOpen} seg={areaSeg} setSeg={setAreaSeg} />}
      {d && section === "data" && <DataView ws={d} p={p} ucName={ucName} />}
      {d && section === "activity" && <ActivityView ws={d} jobs={p.jobs} open={setOpen} />}
      {section === "settings" && <SettingsView p={p} ws={d} sub={setTab} setSub={setSetTab} version={seq} onTeam={() => void ws.reload()} />}
      {openA && <ActionDrawer a={openA} company={p.company} canApprove={p.canApprove} ucName={ucName}
        onClose={() => setOpen(null)} onDone={() => { setOpen(null); void ws.reload(); router.refresh(); }} />}
    </>
  );
}
