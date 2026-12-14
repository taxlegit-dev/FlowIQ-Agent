"use client";
/* The other pages of a company: one page per business area (its actions and its use cases), Data (what FlowIQ read and how
   sure it is), Activity (what happened, newest first) and Settings (use cases, rules, team and reporting date, company, reports). */
import { useState, useTransition } from "react";
import { decideDocument, setCompany } from "@/app/(app)/actions";
import { RulesTab } from "../RulesTab";
import { Icon } from "../shell/Icon";
import { GROUPS, JOB_LABEL, N, UC_SHORT, fmtD, money, type Action, type DocItem, type Workspace } from "./model";
import { Hub, hubStage, live } from "./Hub";
import { SalesPanel } from "./Sales";
import { EV_LABEL, RecheckApplicability, ReportsView, TeamEditor, UseCasesView, missingText, type Job, type Props } from "./parts";

const runType = (j: Job) => j.mode === "actions" ? "Decision applied" : j.mode === "evidence" ? "Documents read" : j.mode === "recheck" || j.sync === false ? "Re-check" : j.mode === "daily" ? "Daily sync" : j.mode === "profile" ? "Applicability" : "Sync";
const runResult = (j: Job) => {
  if (j.error) return j.error;
  const s = j.summary ?? {}, a = N(s.actions_prepared ?? s.kept), c = N(s.closed);
  return s.kept !== undefined || s.actions_prepared !== undefined ? `${a} issue${a === 1 ? "" : "s"} confirmed${c ? ` · ${c} closed` : ""}` : "";
};

function UcStatus({ s }: { s?: { status?: string; reason?: string; missing?: unknown; review?: string; note?: string } }) {
  if (!s || s.status === "disabled") return <span className="pill">Off</span>;
  const m = missingText(s);
  return <><span className={`pill ${s.status === "ok" ? (m ? "warn" : "ok") : "err"}`}>{s.status === "ok" ? (m ? "Ran, partly" : "Ran") : s.status ?? "—"}</span>
    {m && <div className="sub warn">{m}</div>}{s.reason && <div className="sub">{s.reason}</div>}</>;
}

/* ------------------------------------------------------------------ a business area: its actions, then its use cases */
/** An area's checks shown as its sub-categories: those switched on, plus any that still holds actions. */
export function areaSubs(g: (typeof GROUPS)[number], A: Action[], useCases: Props["useCases"]) {
  return g.ucs.filter((u) => useCases.some((x) => x.id === u && x.active) || A.some((a) => a.use_case === u));
}

export function AreaView({ k, sub, setSub, ws, p, ucName, open, seg, setSeg }: { k: string; sub: string; setSub: (u: string) => void; ws: Workspace; p: Props;
  ucName: (u: string) => string; open: (id: string) => void; seg: string; setSeg: (s: string) => void }) {
  const g = GROUPS.find((x) => x.key === k);
  if (!g) return null;
  const all = live(ws.actions).filter((a) => g.ucs.includes(a.use_case));
  const subs = areaSubs(g, all, p.useCases);
  const cur = subs.includes(sub) ? sub : "";
  const A = cur ? all.filter((a) => a.use_case === cur) : all;
  const isOpen = (a: Action) => hubStage(a) !== "closed";
  const openN = (L: Action[]) => L.filter(isOpen).length;
  const stake = A.filter(isOpen).reduce((s, a) => s + N(a.amount_at_stake), 0);
  const label = (u: string) => UC_SHORT[u] ?? ucName(u);
  const desc = cur ? p.useCases.find((u) => u.id === cur)?.summary : "";
  return (
    <section style={{ display: "grid", gap: 16 }}>
      {subs.length > 1 && <nav className="ptabs" role="tablist" aria-label={`${g.label} checks`}>
        <button className="ptab" role="tab" aria-selected={!cur} onClick={() => setSub("")}>All {g.label.toLowerCase()}<span className="cnt">{openN(all)}</span></button>
        {subs.map((u) => { const n = openN(all.filter((a) => a.use_case === u));
          return <button key={u} className={`ptab ${n ? "" : "zero"}`} role="tab" aria-selected={cur === u} onClick={() => setSub(u)}>{label(u)}<span className="cnt">{n}</span></button>; })}
      </nav>}
      {desc && <p className="hint" style={{ margin: "-6px 2px 0" }}>{desc}</p>}
      <div className="figs">
        <div><span>Open issues</span><b>{openN(A)}</b></div>
        <div><span>Money at stake</span><b>{money(stake)}</b></div>
        <div><span>Closed</span><b>{A.filter((a) => !isOpen(a)).length}</b></div>
        <div><span>Achieved - confirmed in Tally</span><b style={{ color: "var(--ok)" }}>{money(A.reduce((s, a) => s + N(a.status === "Closed" ? a.realised : a.realised_so_far), 0))}</b></div>
      </div>
      <Hub A={ws.actions} seg={seg} setSeg={setSeg} ucName={label} open={open} only={cur ? [cur] : g.ucs} />
      {k === "sales" && (ws.sales_pipeline ? <SalesPanel sp={ws.sales_pipeline} />
        : <p className="hint">The pipeline appears here after the first run with Zoho CRM connected (FlowIQ Agent &gt; Connections) and the Sales pipeline check switched on.</p>)}
    </section>
  );
}

/* ------------------------------------------------------------------ documents from the owner's folders */
const DOC_ST: Record<string, [string, string]> = { review: ["To check", "warn"], held: ["Held", "err"], unsupported: ["Not readable", ""], ai_failed: ["Retrying", ""], accepted: ["In use", "ok"] };
function DocRow({ d, types, companyId, canDecide }: { d: DocItem; types: Record<string, string>; companyId: string; canDecide: boolean }) {
  const [t, setT] = useState(d.type || ""), [per, setPer] = useState(d.period || ""), [msg, setMsg] = useState(""), [pending, start] = useTransition();
  const go = (decision: "confirm" | "type" | "ignore") => start(async () => {
    const r = await decideDocument(companyId, d.sha, decision, decision === "type" ? t : undefined, per || undefined);
    setMsg(r.ok ? (decision === "ignore" ? "Left out - applied in a minute" : "Saved - FlowIQ applies it in a minute") : r.error);
  });
  const [lab, cls] = DOC_ST[d.status] ?? [d.status, ""];
  return (
    <tr>
      <td><b>{d.file}</b><div className="sub" title={d.original}>{d.source}{d.original ? ` · ${d.original}` : ""}</div></td>
      <td><span className={`pill ${cls}`}>{lab}</span>{d.rows_flagged > 0 && <div className="sub warn">{d.rows_flagged} row(s) not used</div>}</td>
      <td>{d.type_name || "—"}{d.confidence > 0 && <span className="sub"> · {Math.round(d.confidence * 100)}% sure</span>}{d.period && <div className="sub">Period {d.period}</div>}
        <div className="sub">{d.reasons}</div></td>
      <td style={{ minWidth: 230 }}>{canDecide && d.status !== "unsupported" && <div style={{ display: "grid", gap: 6 }}>
        <div className="btns">{d.type && d.status !== "accepted" && <button className="btn sm pri" disabled={pending} onClick={() => go("confirm")}>Confirm</button>}
          <button className="btn sm" disabled={pending} onClick={() => go("ignore")}>Leave out</button></div>
        <div className="btns"><select aria-label="Document type" value={t} onChange={(e) => setT(e.target.value)}><option value="">Choose the type…</option>
          {Object.entries(types).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>
          <input aria-label="Period" placeholder="YYYY-MM" value={per} onChange={(e) => setPer(e.target.value)} style={{ width: 90 }} />
          <button className="btn sm" disabled={pending || !t} onClick={() => go("type")}>Use as this</button></div>
        {msg && <span className="sub">{msg}</span>}</div>}</td>
    </tr>
  );
}

export function SourcesPanel({ ws, companyId, canDecide }: { ws: Workspace; companyId: string; canDecide: boolean }) {
  const d = ws.documents;
  const [show, setShow] = useState("open");
  const add = (
    <div className="addfolder">
      <div><b>Add a folder</b>
        <ol><li>On the PC where the FlowIQ agent runs, open the agent&apos;s setup page (the button opens it when you are on that PC).</li>
          <li>Under <b>3. Folders with documents</b>, choose the company, click <b>Browse…</b> and pick any folder - any name, anywhere on the PC or the network.</li>
          <li>Click <b>Add folder</b>. FlowIQ reads it within a minute or two; the results appear here.</li></ol>
        <p className="hint" style={{ margin: "6px 0 0" }}>Folders are chosen on the PC itself, so nobody signing in to FlowIQ from elsewhere can make the agent read other folders.</p></div>
      <a className="btn pri" href="http://127.0.0.1:47321/#folders" target="_blank" rel="noreferrer"><Icon name="folder" />Open folder settings on the PC</a>
    </div>);
  if (!d || !d.sources.length) return (
    <div className="panel" style={{ display: "grid", gap: 10 }}><h2>Documents from your folders</h2>
      <p className="hint" style={{ margin: 0 }}>Contact lists, GSTR-2B downloads, invoices, statements, registers, marketplace reports: FlowIQ reads each file, works out what it is and where it is used,
        and asks you here about anything it is not sure of.</p>{add}</div>);
  const open = d.items.filter((x) => x.status === "review" || x.rows_flagged > 0);
  const rows = show === "open" ? open : d.items;
  return (
    <div className="panel" style={{ display: "grid", gap: 10 }}>
      <div className="pagehd"><div><h2>Documents from your folders</h2>
        <p className="hint">{d.processed_at ? `Last read ${fmtD(d.processed_at)}. ` : ""}Files FlowIQ is at least 85% sure about are used; 60-85% wait for you here; anything less is held. Held or unchecked data never enters a figure or an action.</p></div></div>
      {add}
      <div className="tbl"><table><thead><tr><th>Folder</th><th className="n">Files</th><th className="n">In use</th><th className="n">To check</th><th className="n">Held</th><th className="n">Not readable</th><th>Last copied</th></tr></thead><tbody>
        {d.sources.map((s) => <tr key={s.id}><td><b>{s.label}</b><div className="sub">{s.path}</div>{s.status && s.status !== "ok" && <div className="sub err">{s.status}</div>}</td>
          <td className="n">{s.copied}</td><td className="n">{s.accepted ?? "—"}</td><td className="n">{s.review ?? "—"}</td><td className="n">{s.held ?? "—"}</td><td className="n">{s.unsupported ?? "—"}</td>
          <td className="sub">{s.last_copied ? fmtD(s.last_copied) : "—"}{(s.pending ?? 0) > 0 && <div>{s.pending} still being read</div>}</td></tr>)}</tbody></table></div>
      <div className="areas"><button className="chipbtn" aria-pressed={show === "open"} onClick={() => setShow("open")}>To check <span className="cnt">{open.length}</span></button>
        <button className="chipbtn" aria-pressed={show === "all"} onClick={() => setShow("all")}>Everything not in use <span className="cnt">{d.items.length}</span></button></div>
      {rows.length ? <div className="tbl"><table><thead><tr><th>File</th><th>Status</th><th>What FlowIQ thinks it is</th><th>Your decision</th></tr></thead><tbody>
        {rows.map((x) => <DocRow key={x.sha} d={x} types={d.types} companyId={companyId} canDecide={canDecide} />)}</tbody></table></div>
        : <div className="empty">Nothing to check: every file FlowIQ could read is in use.</div>}
      {d.flagged_rows.length > 0 && <details className="more"><summary>Rows not used because a check failed ({d.flagged_rows.length})</summary>
        <div className="tbl"><table><thead><tr><th>File</th><th>Sheet</th><th className="n">Row</th><th>Problem</th></tr></thead><tbody>
          {d.flagged_rows.slice(0, 200).map((r, i) => <tr key={i}><td className="sub">{r.file}</td><td>{r.sheet || "—"}</td><td className="n">{r.row}</td><td>{r.problem}</td></tr>)}</tbody></table></div>
        <p className="hint">Correct these rows in the file itself; FlowIQ picks up the change within a few minutes.</p></details>}
    </div>
  );
}

/* ------------------------------------------------------------------ Data: what FlowIQ read from Tally and how far to trust it */
export function DataView({ ws, p, ucName }: { ws: Workspace; p: Props; ucName: (u: string) => string }) {
  const s = ws.sync ?? {}, ucs = Object.entries(ws.overview.use_cases || {}).filter(([, x]) => x.status !== "disabled");
  const partly = ucs.filter(([, x]) => x.status === "ok" && missingText(x)), failed = ucs.filter(([, x]) => x.status && x.status !== "ok");
  const basis = ws.reporting_date_basis || "sync_date";
  return (
    <section style={{ display: "grid", gap: 16 }}>
      <div className="figs">
        <div><span>Last read from Tally</span><b style={{ fontSize: 18 }}>{s.last_success ? fmtD(s.last_success) : "Never"}</b></div>
        <div><span>Books up to</span><b style={{ fontSize: 18 }}>{s.books_as_of ? fmtD(s.books_as_of, false) : "—"}</b></div>
        <div><span>Overdue measured as of</span><b style={{ fontSize: 18 }}>{ws.figures?.reporting_date ? fmtD(ws.figures.reporting_date, false) : "—"}</b></div>
        <div><span>Use cases that ran</span><b style={{ fontSize: 18 }}>{ucs.length - failed.length} of {ucs.length}</b></div>
      </div>
      <p className="hint">Every overdue day, ageing bucket and DSO is measured at one date ({basis === "latest_voucher" ? "the latest voucher in Tally" : basis === "today" ? "today" : /^\d{4}/.test(basis) ? `fixed: ${fmtD(basis, false)}` : "the day of the sync"}). Change it in Settings &gt; Team and reporting date.
        The data stays on the PC; only what this page needs is read from the agent.</p>
      <SourcesPanel ws={ws} companyId={p.company.id} canDecide={p.canApprove} />
      {(partly.length > 0 || failed.length > 0) && <div className="panel"><h2>Data that limits the checks</h2><div style={{ height: 6 }} />
        <div className="tbl"><table><thead><tr><th>Use case</th><th>What is missing or failed</th></tr></thead><tbody>
          {[...failed, ...partly].map(([uc, x]) => <tr key={uc}><td><b>{ucName(uc)}</b> <span className="sub mono">{uc}</span></td><td><UcStatus s={x} /></td></tr>)}</tbody></table></div></div>}
      <div className="panel"><h2>Use cases on this company</h2><div style={{ height: 6 }} />
        <div className="tbl"><table><thead><tr><th>Use case</th><th className="n">Open actions</th><th>Status</th></tr></thead><tbody>
          {ucs.map(([uc, x]) => <tr key={uc}><td><b>{ucName(uc)}</b> <span className="sub mono">{uc}</span></td>
            <td className="n">{live(ws.actions).filter((a) => a.use_case === uc && a.status !== "Closed").length}</td><td><UcStatus s={x} /></td></tr>)}</tbody></table></div></div>
      {ws.overview.profile_review && <div className="panel"><h2>Does each use case fit this business?</h2><p className="hint">{ws.overview.profile_review.summary}</p>
        <div className="tbl"><table><tbody>{ws.overview.profile_review.use_cases.map((x) => (
          <tr key={x.use_case}><td style={{ width: 220 }}><b>{ucName(x.use_case)}</b></td><td><span className={`pill ${x.agree ? "ok" : "warn"}`}>{x.proposed_outcome}</span></td>
            <td>{x.owner_explanation}{x.concern && <div className="warn sub">{x.concern}</div>}</td></tr>))}</tbody></table></div>
        {p.isOwner && <RecheckApplicability companyId={p.company.id} />}</div>}
      {ws.rule_suggestions.length > 0 && <div className="panel"><h2>What FlowIQ&apos;s review suggests changing in the rules</h2>
        <p className="hint">Patterns behind items the review cleared as not an issue. Change them in Settings &gt; Rules; FlowIQ re-checks straight away.</p>
        <ul style={{ margin: 0, paddingLeft: 18, display: "grid", gap: 4, fontSize: 13.5 }}>{[...new Set(ws.rule_suggestions.map((x) => x.suggestion))].slice(0, 8).map((x) => <li key={x}>{x}</li>)}</ul></div>}
    </section>
  );
}

/* ------------------------------------------------------------------ Activity: runs, messages, replies and Tally results, newest first */
export function ActivityView({ ws, jobs, open }: { ws: Workspace; jobs: Job[]; open: (id: string) => void }) {
  const [kind, setKind] = useState("");
  type Ev = { at: string; kind: string; party: string; text: string; id?: string; amount?: number };
  const ev: Ev[] = [];
  live(ws.actions).forEach((a) => (a.comm?.events ?? []).forEach((e) => ev.push({ at: e.at, kind: e.kind, party: a.party || a.title, id: a.finding_id,
    text: e.kind === "tally" ? `${e.text || "Payment seen in Tally"}` : e.subject || e.text || EV_LABEL[e.kind] || e.kind, amount: e.amount })));
  live(ws.actions).filter((a) => a.status === "Closed" && a.closed_on).forEach((a) => ev.push({ at: a.closed_on, kind: "closed", party: a.party || a.title, id: a.finding_id,
    text: `Closed: ${a.closed_reason || "confirmed in Tally"}`, amount: N(a.realised) || undefined }));
  jobs.forEach((j) => ev.push({ at: j.updated_at ?? j.created_at, kind: "run", party: runType(j), text: `${JOB_LABEL[j.status] ?? j.status}${runResult(j) ? " · " + runResult(j) : ""}` }));
  const kinds = [...new Set(ev.map((e) => e.kind))];
  const rows = ev.filter((e) => !kind || e.kind === kind).sort((a, b) => (a.at < b.at ? 1 : -1)).slice(0, 300);
  const lab = (k: string) => (k === "run" ? "Run" : k === "closed" ? "Closed" : k === "tally" ? "Tally" : EV_LABEL[k] ?? k);
  return (
    <section style={{ display: "grid", gap: 12 }}>
      <div className="areas"><button className="chipbtn" aria-pressed={!kind} onClick={() => setKind("")}>Everything <span className="cnt">{ev.length}</span></button>
        {kinds.map((k) => <button key={k} className="chipbtn" aria-pressed={kind === k} onClick={() => setKind(k)}>{lab(k)} <span className="cnt">{ev.filter((e) => e.kind === k).length}</span></button>)}</div>
      {rows.length ? <div className="panel"><div className="tbl"><table><thead><tr><th>When</th><th>What</th><th>Who</th><th>Detail</th><th className="n">Amount</th></tr></thead><tbody>
        {rows.map((e, i) => <tr key={i} className={e.id ? "click" : ""} onClick={() => e.id && open(e.id)}><td className="sub">{fmtD(e.at)}</td><td><span className="pill">{lab(e.kind)}</span></td>
          <td>{e.party}</td><td>{e.text}</td><td className="n">{e.amount ? money(e.amount) : ""}</td></tr>)}</tbody></table></div></div>
        : <div className="empty">Nothing has happened yet on this company.</div>}
    </section>
  );
}

/* ------------------------------------------------------------------ Settings */
const STABS: [string, string][] = [["usecases", "Use cases"], ["rules", "Rules"], ["folders", "Documents and folders"], ["team", "Team and reporting date"], ["company", "Company"], ["reports", "Reports"]];
function CompanyForm({ company, isOwner }: Props) {
  const [f, setF] = useState({ enabled: company.enabled, run_time: company.run_time, timezone: company.timezone, preview_only: company.preview_only });
  const [msg, setMsg] = useState("");
  const [pending, start] = useTransition();
  return (
    <div className="panel" style={{ maxWidth: 760 }}><h2>Company settings</h2>
      <div className="form">
        <label className="row" style={{ justifyContent: "flex-start" }}><input type="checkbox" checked={f.enabled} disabled={!isOwner} onChange={(e) => setF({ ...f, enabled: e.target.checked })} style={{ flex: "none" }} /> <span>Daily sync and checks on</span></label>
        <label className="row" style={{ justifyContent: "flex-start" }}><input type="checkbox" checked={f.preview_only} disabled={!isOwner} onChange={(e) => setF({ ...f, preview_only: e.target.checked })} style={{ flex: "none" }} /> <span>Preview only (nothing can be approved or sent)</span></label>
        <label>Daily run time</label><input type="time" value={f.run_time} disabled={!isOwner} onChange={(e) => setF({ ...f, run_time: e.target.value })} />
        <label>Time zone</label><input value={f.timezone} disabled={!isOwner} onChange={(e) => setF({ ...f, timezone: e.target.value })} />
        <p className="hint">Tally entries are switched on or off for each company in the agent&apos;s setup page on the PC ({company.tally_write ? "currently on" : "currently off"}).</p>
        {isOwner && <div className="btns"><button className="btn pri" disabled={pending} onClick={() => start(async () => { const r = await setCompany(company.id, f); setMsg(r.ok ? "Saved" : r.error); })}>Save</button>{msg && <span className={msg === "Saved" ? "ok" : "err"}>{msg}</span>}</div>}
      </div></div>
  );
}
export function SettingsView({ p, ws, sub, setSub, version, onTeam }: { p: Props; ws?: Workspace; sub: string; setSub: (s: string) => void; version: number | null; onTeam: () => void }) {
  const t = STABS.some(([k]) => k === sub) ? sub : "usecases";
  return (
    <section style={{ display: "grid", gap: 14 }}>
      <div className="segtabs" role="tablist">{STABS.map(([k, l]) => <button key={k} className="seg" aria-pressed={t === k} onClick={() => setSub(k)}>{l}</button>)}</div>
      {t === "usecases" && <UseCasesView {...p} />}
      {t === "rules" && <RulesTab companyId={p.company.id} hasAgent={p.company.has_agent} version={version} selected={p.useCases.filter((u) => u.active).map((u) => u.id)}
        keptTitles={live(ws?.actions ?? []).map((a) => a.title)} />}
      {t === "folders" && (ws ? <SourcesPanel ws={ws} companyId={p.company.id} canDecide={p.canApprove} /> : <div className="empty">Reading this company from the FlowIQ agent on the PC…</div>)}
      {t === "team" && <TeamEditor companyId={p.company.id} isOwner={p.isOwner} team={ws?.team} basis={ws?.reporting_date_basis} booksAsOf={ws?.sync?.books_as_of ?? ""} hasAgent={p.company.has_agent} onSaved={onTeam} />}
      {t === "company" && <CompanyForm {...p} />}
      {t === "reports" && <ReportsView companyId={p.company.id} hasAgent={p.company.has_agent} version={version} />}
    </section>
  );
}
