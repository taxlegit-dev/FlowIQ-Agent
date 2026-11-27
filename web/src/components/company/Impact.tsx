"use client";
/* Business Impact (the value FlowIQ delivered, with the evidence), in the CFO reporting language of the Finance Overview:
   a green band with what was achieved in the period and the finding-to-value ribbon, the four outcome metrics (rules.yaml
   outcome_mapping), before and after, value over time, impact by use case and an evidence ledger of every action.
   The calculations are the approved, checked ones:
   - a period is compared end of day to end of day, from the daily figures FlowIQ keeps after every run
     ("This month" = from the last figures before the 1st; "Last week" = 7 calendar days, not 7 saved days);
   - achieved = money a later Tally entry confirms (part payments included), counted on the day Tally showed it;
   - "collected from customers" counts only payments on customer reminders (supplier refunds are shown separately);
   - money at stake adds up open issues: one customer can be in two issues (overdue and over the limit), so it can be higher
     than the overdue amount. */
import { useMemo, useState } from "react";
import { downloadReport } from "@/app/(app)/actions";
import { Icon } from "../shell/Icon";
import { N, NOCASH, fmtD, groupLabel, money, stageOf, typeLabel, type Action, type Day, type Workspace } from "./model";
import { live } from "./Hub";
import { Bar, FX, Lines, signed } from "./fx";
import { toast } from "./parts";

const day = (v?: string | null) => String(v ?? "").slice(0, 10);
const addDays = (d: string, n: number) => { const x = new Date(d + "T00:00:00Z"); x.setUTCDate(x.getUTCDate() + n); return x.toISOString().slice(0, 10); };
const CUSTOMER = new Set(["reminder", "route_dispute", "dues_review"]);

export function days(ws: Workspace): Day[] { return (ws.daily ?? []).filter((x) => x && x.date).sort((a, b) => (a.date < b.date ? -1 : 1)); }
function at(D: Day[], date: string): Day | undefined { let s: Day | undefined; for (const x of D) if (x.date <= date) s = x; return s ?? D[0]; }

export type Range = { from: string; to: string; key: "month" | "week" | "custom" };
export function preset(D: Day[], key: "month" | "week"): Range {
  const to = D.length ? D[D.length - 1]!.date : "";
  if (!to) return { from: "", to: "", key };
  const from = key === "week" ? addDays(to, -7) : addDays(to.slice(0, 8) + "01", -1);   // end of the day before the 1st
  return { from: from < D[0]!.date ? D[0]!.date : from, to, key };
}

function measure(ws: Workspace, A: Action[], D: Day[], from: string, to: string) {
  const a = at(D, from)!, b = at(D, to)!;
  const inR = D.filter((x) => x.date > from && x.date <= to);
  const byId = new Map(A.map((x) => [x.finding_id, x]));
  let cash = 0, pays = 0, other = 0; const byP: Record<string, { party: string; amt: number; n: number; last: string; id?: string }> = {};
  let msgs = 0, esc = 0;
  inR.forEach((x) => (x.today?.events ?? []).forEach((e) => {
    if (e.kind === "escalation") esc++;
    if ((e.kind === "email" || e.kind === "whatsapp" || e.kind === "escalation")) msgs++;
    if (e.kind !== "tally" || !N(e.amount)) return;
    const t = byId.get(e.finding_id ?? "")?.type ?? "";
    if (!CUSTOMER.has(t)) { other += N(e.amount); return; }
    cash += N(e.amount); pays++;
    const k = e.party || "—", r = (byP[k] = byP[k] ?? { party: k, amt: 0, n: 0, last: x.date, id: e.finding_id });
    r.amt += N(e.amount); r.n++; r.last = x.date;
  }));
  // achieved by each action in the period: part payments on the day Tally showed them, plus the amount that closed it
  const top = A.map((x) => {
    let tot = 0, last = "", prev = 0;
    (x.realised_log ?? []).forEach((r) => { const amt = N(r.amount) - prev; prev = N(r.amount); const d = day(r.at); if (amt && d > from && d <= to) { tot += amt; last = d; } });
    if (stageOf(x) === "closed" && day(x.closed_on) > from && day(x.closed_on) <= to) { const amt = N(x.realised) - prev; if (amt > 0) { tot += amt; last = day(x.closed_on); } }
    return { x, tot, last };
  }).filter((r) => r.tot > 0).sort((p, q) => q.tot - p.tot);
  const C = A.map((x) => x.comm).filter((c) => c && c.messages_sent > 0 && /customer|supplier/.test(c.group || ""));
  const dd: number[] = [];
  C.forEach((c) => { const t = (c!.events ?? []).find((e) => e.kind === "tally"); if (t && c!.first_sent) { const n = (Date.parse(day(t.at)) - Date.parse(day(c!.first_sent))) / 864e5; if (Number.isFinite(n) && n >= 0) dd.push(n); } });
  return {
    a, b, from, to, cash, pays, other, parties: Object.keys(byP).length, top, rec: Object.values(byP).sort((p, q) => q.amt - p.amt),
    ach: N(b.actions.realised) - N(a.actions.realised), closed: N(b.actions.closed) - N(a.actions.closed), msgs, esc,
    replied: C.filter((c) => c!.replied).length, messaged: C.length, avgDays: dd.length ? dd.reduce((s, x) => s + x, 0) / dd.length : null,
    waiting: A.filter((x) => x.comm?.state === "draft_ready").length,
  };
}


type Row = { id: string; uc: string; area: string; party: string; title: string; stake: number; now: number | null; exp: number; estd: boolean; nocash: boolean;
  ach: number; stage: "Found" | "Sent" | "Closed"; found: string; last: string; days: number | ""; action: string; change: string; fu: string };
function rowsOf(A: Action[], ucName: (u: string) => string): Row[] {
  const today = new Date().toISOString().slice(0, 10);
  const dd = (a: string, b?: string) => (a ? Math.max(0, Math.round((Date.parse(b || today) - Date.parse(a)) / 864e5)) : "");
  return A.map((a) => {
    const st = stageOf(a), stage = st === "closed" ? "Closed" : st === "followup" ? "Sent" : "Found";
    const sent = a.executed_at && N(a.amount_sent) ? N(a.amount_sent) : 0;       // measured against what was at stake when FlowIQ acted
    const nocash = NOCASH.has(a.type);
    const stake = sent || N(a.amount_at_stake);
    const est = nocash ? 0 : N(a.expected_impact) || sent;
    const now = stage !== "Closed" && sent && Math.abs(N(a.amount_at_stake) - sent) > 1 ? N(a.amount_at_stake) : null;
    const ach = stage === "Closed" ? N(a.realised) : N(a.realised_so_far);
    const f0 = day(a.first_seen), x0 = day(a.executed_at), found = x0 && (!f0 || x0 < f0) ? x0 : f0;
    const c = a.comm;
    return { id: a.finding_id, uc: a.use_case, area: groupLabel(a.use_case), party: a.party || "", title: a.title || ucName(a.use_case), stake, now, exp: est, estd: est > 0, nocash, ach,
      stage, found, last: day(a.closed_on || a.executed_at || found), days: stage === "Closed" ? dd(found, day(a.closed_on)) : dd(found),
      action: a.executed_at ? `${typeLabel(a.type)} sent ${fmtD(a.executed_at, false)}${(a.sent_to ?? []).length ? ` to ${(a.sent_to ?? []).join(", ")}` : ""}` : `Prepared: ${typeLabel(a.type)} - awaiting your approval`,
      change: stage === "Closed" ? `Resolved in Tally: ${a.closed_reason || "confirmed"}` : N(a.realised_so_far) ? `Partly received in Tally: ${money(a.realised_so_far)}` : stage === "Sent" ? "No change in Tally yet since the action" : "Open in Tally",
      fu: c ? `${c.messages_sent} sent${c.reminders_sent ? ` · ${c.reminders_sent} reminder${c.reminders_sent > 1 ? "s" : ""}` : ""}${c.escalated ? " · escalated" : ""} · ${c.last_reply ? c.last_reply.label : "no reply yet"}` : "" };
  });
}

const BA: [string, (d: Day) => number | undefined, "m" | "d" | "n", number][] = [
  ["Receivables (ledger balance)", (d) => d.position?.receivables, "m", 0], ["Overdue from customers", (d) => d.receivables?.overdue, "m", -1],
  ["Overdue more than 60 days", (d) => d.receivables?.over_60, "m", -1], ["Payables (ledger balance)", (d) => d.position?.payables, "m", 0],
  ["Payables overdue", (d) => d.payables?.overdue, "m", 0], ["Cash and bank", (d) => d.position?.cash_bank, "m", 1],
  ["Days sales outstanding", (d) => d.position?.dso ?? undefined, "d", -1], ["Days payables outstanding", (d) => d.position?.dpo ?? undefined, "d", 0],
  ["Open issues", (d) => d.findings?.open, "n", -1], ["Money at stake in open issues", (d) => d.findings?.at_stake, "m", -1],
  ["Achieved to date", (d) => d.actions?.realised, "m", 1], ["Messages sent to date", (d) => d.followups?.messages_sent, "n", 0]];
const fmtV = (v: number | undefined, k: string) => (v == null || !Number.isFinite(Number(v)) ? "—" : k === "m" ? money(v) : k === "d" ? `${Number(v).toFixed(1)} days` : String(Math.round(v)));

/* ---------------------------------------------------------------- the four outcome metrics (rules.yaml outcome_mapping) */
const OUT: Record<string, [string, string]> = { cash_released: ["Cash released", "#178548"], cost_saved: ["Cost saved", "#3B5FC0"],
  margin_protected: ["Margin protected", "#A8790B"], risk_prevented: ["Risk prevented", "#B0476A"] };
const OUT_KEYS = Object.keys(OUT);
type Tot = { n: number; closed: number; stake: number; pot: number; acted: number; ach: number; achE: number; achP: number; open: number; openN: number; closedStake: number };
const blank = (): Tot => ({ n: 0, closed: 0, stake: 0, pot: 0, acted: 0, ach: 0, achE: 0, achP: 0, open: 0, openN: 0, closedStake: 0 });
function addTo(t: Tot, r: Row, inP: number) {
  t.n++; t.stake += r.stake; if (r.estd) { t.pot += r.exp; t.achE += Math.min(r.ach, r.exp); } if (r.stage !== "Found") t.acted += r.stake;
  t.ach += r.ach; t.achP += inP; if (r.stage === "Closed") { t.closed++; t.closedStake += r.stake; } else { t.open += r.stake; t.openN++; }
}
const ST_L = { Found: "Not yet acted on", Sent: "Sent, waiting for Tally", Closed: "Closed" } as const;
const ST_C = { Found: "info", Sent: "wait", Closed: "closed" } as const;

/** The Overview's "Impact this month": four figures and the actions that achieved most. */
export function ImpactStrip({ ws }: { ws: Workspace }) {
  const D = days(ws), A = live(ws.actions);
  if (!D.length) return <div className="empty">The impact appears after the first full run: FlowIQ keeps the end-of-day figures from then on.</div>;
  const r = preset(D, "month"), X = measure(ws, A, D, r.from, r.to);
  return (
    <div className="fx-strip">
      <div className="fx-sq"><div className="hero"><span>Achieved, confirmed in Tally</span><b>{money(X.ach)}</b><small>{X.closed} issue{X.closed === 1 ? "" : "s"} resolved</small></div>
        <div><span>Collected after follow-up</span><b>{money(X.cash)}</b><small>{X.pays ? `${X.pays} payment${X.pays === 1 ? "" : "s"} from ${X.parties} customer${X.parties === 1 ? "" : "s"}` : "no customer payments yet"}</small></div>
        <div><span>Messages sent</span><b>{X.msgs}</b><small>{X.messaged ? `${Math.round(X.replied / X.messaged * 100)}% have replied` : "first messages and reminders"}</small></div>
        <div><span>Still at stake</span><b>{money(X.b.findings?.at_stake)}</b><small>{N(X.b.findings?.open)} open issue{N(X.b.findings?.open) === 1 ? "" : "s"}</small></div></div>
      {X.top.length > 0 && <div className="imp-l">{X.top.slice(0, 3).map((t, i) => <div key={t.x.finding_id}><span className="r">{i + 1}</span>
        <span>{t.x.party || t.x.title}<span className="sub">{typeLabel(t.x.type)} · {fmtD(t.last, false)}</span></span><span className="a" style={{ color: "var(--ok)" }}>{money(t.tot)}</span></div>)}</div>}
    </div>
  );
}

function Activity({ D, from, to }: { D: Day[]; from: string; to: string }) {
  const tal = { new: 0, cancelled: 0, changed: 0 }, k: Record<string, number> = { approval: 0, email: 0, whatsapp: 0, reply: 0, escalation: 0, closed: 0, tally: 0 };
  let rcpt = 0, dec = 0; const evs: (Day["today"]["events"][number] & { date: string })[] = [];
  D.filter((x) => x.date > from && x.date <= to).forEach((x) => {
    (x.today?.tally ?? []).forEach((v) => { const c = v.change === "new" ? "new" : v.change === "cancelled" ? "cancelled" : "changed"; tal[c]++; });
    (x.today?.events ?? []).forEach((e) => { if (k[e.kind] != null) k[e.kind]!++; if (e.kind === "reply" && e.label === "Decision recorded") dec++; if (e.kind === "tally") rcpt += N(e.amount);
      if (["closed", "reply", "escalation", "tally"].includes(e.kind)) evs.push({ ...e, date: x.date }); });
  });
  const lab: Record<string, string> = { closed: "Closed", reply: "Reply", escalation: "Escalated", tally: "Tally" };
  return (
    <div style={{ display: "grid", gap: 12, marginTop: 10 }}>
      <div className="fx-act4">
        <div><span>Tally entries</span><b>{tal.new + tal.changed + tal.cancelled}</b><small>{tal.new} new · {tal.changed} changed · {tal.cancelled} cancelled</small></div>
        <div><span>Actions</span><b>{k.approval}</b><small>approved · {k.email} emails · {k.whatsapp} WhatsApp · {k.escalation} escalations</small></div>
        <div><span>Responses</span><b>{(k.reply ?? 0) - dec}</b><small>replies · {dec} team decisions · {k.tally} payments seen ({money(rcpt)})</small></div>
        <div><span>Closed</span><b>{k.closed}</b><small>issue{k.closed === 1 ? "" : "s"} closed in Tally</small></div></div>
      <div className="ba-ev">
        {evs.slice().reverse().map((e, i) => <div key={i}><span className="sub">{fmtD(e.date, false).replace(/ \d{4}$/, "")}</span><span><b>{e.party || ""}</b> · {e.label ? e.label + (e.text ? ": " + e.text : "") : e.text || lab[e.kind]}</span><span className="sub">{lab[e.kind] || e.kind}</span></div>)}
        {!evs.length && <div className="sub">Nothing recorded in this period.</div>}</div>
    </div>
  );
}

export function ImpactView({ ws, companyId, ucName, open }: { ws: Workspace; companyId: string; ucName: (u: string) => string; open: (id: string) => void }) {
  const D = days(ws), A = useMemo(() => live(ws.actions), [ws.actions]);
  const [range, setRange] = useState<Range>(() => preset(D, "month"));
  const [f, setF] = useState({ q: "", metric: "", uc: "", st: "", sort: "achieved", min: 0, all: false });
  const all = useMemo(() => rowsOf(A, ucName), [A, ucName]);
  const om = ws.figures?.outcome_metric?.use_case_metric ?? {};
  const metric = (uc: string) => om[uc] ?? "unclassified";
  const get = async (path: string) => {
    toast("Fetching the report from the PC…");
    const r = await downloadReport(companyId, path);
    if (!r.ok) return toast(r.error);
    const bin = Uint8Array.from(atob(r.data.b64), (ch) => ch.charCodeAt(0));
    const url = URL.createObjectURL(new Blob([bin]));
    Object.assign(document.createElement("a"), { href: url, download: r.data.name }).click();
    URL.revokeObjectURL(url);
  };
  if (!D.length && !all.length) return <div className="empty">The impact appears after the first full run: FlowIQ keeps the end-of-day figures from then on.</div>;
  const X = D.length ? measure(ws, A, D, range.from, range.to) : null;
  const inP = new Map((X?.top ?? []).map((t) => [t.x.finding_id, t.tot]));
  const T = blank(), byM: Record<string, Tot> = {}, byU: Record<string, Tot & { uc: string; metric: string }> = {};
  [...OUT_KEYS, "unclassified"].forEach((k) => (byM[k] = blank()));
  all.forEach((r) => { const p = inP.get(r.id) ?? 0, mk = metric(r.uc); addTo(T, r, p); addTo(byM[mk] ?? (byM[mk] = blank()), r, p);
    addTo(byU[r.uc] ?? (byU[r.uc] = { ...blank(), uc: r.uc, metric: mk }), r, p); });
  const ucs = Object.values(byU).sort((a, b) => (b.ach + b.pot) - (a.ach + a.pot) || b.stake - a.stake);
  const mxF = Math.max(T.stake, 1);
  const keyOf = { achieved: (r: Row) => -(inP.get(r.id) ?? 0) * 1e3 - r.ach - r.stake / 1e9, amount: (r: Row) => -r.stake, impact: (r: Row) => -(r.estd ? r.exp : 0),
    newest: (r: Row) => -Date.parse(r.last || "1970-01-01"), oldest: (r: Row) => -N(r.days) }[f.sort] ?? ((r: Row) => -r.ach);
  const L = all.filter((r) => r.stake >= f.min && (!f.metric || metric(r.uc) === f.metric) && (!f.uc || r.uc === f.uc) && (!f.st || r.stage === f.st)
    && (!f.q || `${r.party} ${r.title} ${r.area} ${ucName(r.uc)}`.toLowerCase().includes(f.q.toLowerCase()))).sort((a, b) => keyOf(a) - keyOf(b));
  const shown = f.all ? L : L.slice(0, 40);
  const fl = [f.metric && (OUT[f.metric]?.[0] ?? "Unclassified"), f.uc && ucName(f.uc), f.st && ST_L[f.st as keyof typeof ST_L], f.q && `“${f.q}”`, f.min && `₹${f.min / 1e5} L+`].filter(Boolean);
  const csv = () => {
    const q = (v: unknown) => { const t = String(v ?? ""); return /[",\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t; };
    const head = ["Outcome", "Use case", "Area", "Party", "Issue", "What changed", "Action", "Amount at stake (Rs)", "Potential (Rs)", "Achieved to date (Rs)", "Achieved in period (Rs)", "Status", "Days", "Found on", "Latest activity", "Follow-ups"];
    const lines = [head.join(",")].concat(L.map((r) => [OUT[metric(r.uc)]?.[0] ?? "Unclassified", ucName(r.uc), r.area, r.party, r.title, r.change, r.action, Math.round(r.stake), r.estd ? Math.round(r.exp) : "",
      Math.round(r.ach), Math.round(inP.get(r.id) ?? 0), ST_L[r.stage], r.days, r.found, r.last, r.fu].map(q).join(",")));
    const url = URL.createObjectURL(new Blob(["﻿" + lines.join("\r\n")], { type: "text/csv" }));
    Object.assign(document.createElement("a"), { href: url, download: `FlowIQ_Impact_${new Date().toISOString().slice(0, 10)}.csv` }).click();
    URL.revokeObjectURL(url);
  };
  const sel = (key: "from" | "to") => <select aria-label={key === "from" ? "From" : "To"} value={range[key]} onChange={(e) => setRange({ ...range, [key]: e.target.value, key: "custom" })}>
    {D.map((x) => <option key={x.date} value={x.date}>{fmtD(x.date, false)}</option>)}</select>;
  const a0 = X?.a, b0 = X?.b;
  const ba = a0 && b0 ? BA.map(([l, g, kd, good]) => { const va = g(a0), vb = g(b0); return { l, kd, good, a: va, b: vb, d: va != null && vb != null ? Number(vb) - Number(va) : null }; })
    .filter((x) => x.a != null || x.b != null) : [];
  const trend = D.filter((x) => x.date >= range.from && x.date <= range.to).map((x) => ({ date: x.date, ach: N(x.actions?.realised), stake: N(x.findings?.at_stake), od: N(x.receivables?.overdue) }));
  const mcard = (k: string) => {
    const m = byM[k]!, [l, col] = OUT[k]!, risk = k === "risk_prevented", pc = m.pot ? Math.min(100, m.achE / m.pot * 100) : null;
    if (!m.n) return <div key={k} className="fx-m empty-m" style={{ "--mc": col } as React.CSSProperties}><span className="l"><i />{l}</span><span className="v">—</span><span className="s">No {l.toLowerCase()} items for the checks switched on</span></div>;
    return (
      <button key={k} className={`fx-m fx-b ${f.metric === k ? "on" : ""}`} style={{ "--mc": col } as React.CSSProperties} aria-pressed={f.metric === k}
        onClick={() => { setF({ ...f, metric: f.metric === k ? "" : k }); setTimeout(() => document.getElementById("fxLedger")?.scrollIntoView({ block: "start", behavior: "smooth" }), 30); }}>
        <span className="l"><i />{l}</span><span className="v">{money(risk ? m.closedStake : m.ach)}</span>
        <span className="s">{risk ? `exposure closed · ${money(m.ach)} confirmed` : `confirmed in Tally · ${money(m.achP)} in this period`}</span>
        <Bar v={risk ? m.closedStake : m.ach} mx={risk ? m.stake : m.pot || m.stake} col={col} />
        <span className="g"><span>{risk ? "Exposure found" : "Potential"} <b>{money(risk ? m.stake : m.pot)}</b></span><span>{m.closed}/{m.n} closed{pc != null && !risk ? ` · ${Math.round(pc)}%` : ""}</span></span>
      </button>);
  };
  const rem = (x?: Action) => { const c = x?.comm; return c ? (c.reminders_sent ? `after ${c.reminders_sent} reminder${c.reminders_sent > 1 ? "s" : ""}` : "after the first message") : ""; };
  const byId = new Map(A.map((x) => [x.finding_id, x]));
  return (
    <section className="fx-page">
      <section className="hero fx-hero" aria-label="Value delivered">
        <div className="fx-hl">
          <div className="hx-k"><span className="live"><i />Confirmed in Tally</span>{X && <span>End of {fmtD(X.a.date, false)} to end of {fmtD(X.b.date, false)}</span>}</div>
          <div className="hx-big"><span className="v">{money(X?.ach ?? 0)}</span>
            <span className="t">achieved in this period · <b>{X?.closed ?? 0}</b> issue{X?.closed === 1 ? "" : "s"} resolved · <b>{money(X?.cash ?? 0)}</b> collected from customers after follow-up</span></div>
          <div className="fx-per">
            <button className="chipbtn" aria-pressed={range.key === "month"} onClick={() => setRange(preset(D, "month"))}>This month</button>
            <button className="chipbtn" aria-pressed={range.key === "week"} onClick={() => setRange(preset(D, "week"))}>Last week</button>
            {D.length > 0 && <span className="fx-dr">{sel("from")}<span>to</span>{sel("to")}</span>}</div>
          <div className="fx-act">
            <button className="btn sm fx-onG" onClick={() => void get("download/impact_report.xlsx")} title="Excel workbook: overview plus one sheet per use case"><Icon name="download" />Impact report (Excel)</button>
            <button className="btn sm fx-onG" onClick={() => void get(`download/action_report_${range.key === "week" ? "weekly" : "monthly"}.pdf`)}><Icon name="download" />Action report (PDF)</button></div>
        </div>
        <div className="ribbon"><h3>From finding to confirmed value <span>all actions to date</span></h3>
          {([["Found", T.stake, ""], ["Potential", T.pot, ""], ["Acted on", T.acted, "act"], ["Achieved", T.ach, "rel"]] as const).map(([l, v, k]) =>
            <div key={l} className={`rb-row ${k}`}><span>{l}</span><span className="rb-track"><i style={{ width: `${Math.max(v ? 1.5 : 0, v / mxF * 100).toFixed(1)}%` }} /></span><b>{money(v)}</b></div>)}
          <div className="rb-foot"><b>{T.pot ? Math.round(T.achE / T.pot * 100) : 0}%</b> of the potential realised · <b>{money(T.open)}</b> still open in {T.openN} issue{T.openN === 1 ? "" : "s"} ·
            Achieved = money a later Tally entry confirms (a receipt, a reversal, a credit note).</div></div>
      </section>

      <section className="fx-ms" aria-label="Value by outcome">{OUT_KEYS.map(mcard)}</section>

      {X && <div className="statement">
        <div className="good"><span>Collected from customers after follow-up</span><b>{money(X.cash)}</b><small>{X.pays ? `${X.pays} payment${X.pays === 1 ? "" : "s"} from ${X.parties} customer${X.parties === 1 ? "" : "s"}` : "no customer payments in this period"}{X.other > 0 ? ` · plus ${money(X.other)} from suppliers and others` : ""}</small></div>
        <div className={N(X.b.receivables?.overdue) > N(X.a.receivables?.overdue) ? "risk" : ""}><span>Overdue from customers</span><b>{money(X.b.receivables?.overdue)}</b><small>{signed(N(X.b.receivables?.overdue) - N(X.a.receivables?.overdue))} since {fmtD(X.a.date, false)}</small></div>
        <div><span>Days sales outstanding</span><b>{X.b.position?.dso != null ? `${Math.round(N(X.b.position.dso))} days` : "—"}</b><small>{X.a.position?.dso != null && X.b.position?.dso != null ? `${Math.round(N(X.b.position.dso) - N(X.a.position.dso)) >= 0 ? "up" : "down"} ${Math.abs(Math.round(N(X.b.position.dso) - N(X.a.position.dso)))} days since ${fmtD(X.a.date, false)}` : "needs customer billing in Tally"}</small></div>
        <div><span>Follow-up</span><b>{X.msgs} message{X.msgs === 1 ? "" : "s"}</b><small>{X.messaged ? `${Math.round(X.replied / X.messaged * 100)}% replied` : "first messages and reminders"}{X.avgDays != null ? ` · paid ${Math.round(X.avgDays)} days after the first message` : ""} · {X.esc} escalation{X.esc === 1 ? "" : "s"}</small></div>
      </div>}

      {X && <div className="fx-2 even">
        <div className="panel"><div className="fx-h"><h2>Before and after</h2><span className="sub">End of {fmtD(X.a.date, false)} → end of {fmtD(X.b.date, false)}</span></div>
          <div className="fx-ba">{ba.map((x) => { const better = !!x.d && !!x.good && x.d * x.good > 0, worse = !!x.d && !!x.good && x.d * x.good < 0, mx = Math.max(Math.abs(N(x.a)), Math.abs(N(x.b)), 1);
            return <div key={x.l} className="fx-br"><span className="l">{x.l}</span>
              <span className="tr"><i className="a" style={{ left: `${(Math.abs(N(x.a)) / mx * 96).toFixed(1)}%` }} /><i className={`b ${better ? "up" : worse ? "dn" : ""}`} style={{ left: `${(Math.abs(N(x.b)) / mx * 96).toFixed(1)}%` }} /></span>
              <span className="n">{fmtV(x.a, x.kd)} → <b>{fmtV(x.b, x.kd)}</b></span>
              <span className={`d ${better ? "up" : worse ? "dn" : ""}`}>{x.d ? `${x.d > 0 ? "+" : "−"}${fmtV(Math.abs(x.d), x.kd)}` : "no change"}</span></div>; })}</div>
          <p className="hint">Hollow dot: start of the period · filled dot: end (green when it moved the right way, red when the wrong way). Positions are read from Tally at the end of each day;
            FlowIQ&apos;s own contribution is what was achieved, the position also moves for other reasons.</p></div>
        <div className="panel"><div className="fx-h"><h2>Value over time</h2><span className="sub">Each day in the period</span></div>
          <Lines pts={trend} label="Impact trend" h={260} series={[["ach", "Achieved to date", FX.in], ["stake", "Money at stake in open issues", FX.c], ["od", "Overdue from customers", "var(--crit)"]]} /></div>
      </div>}

      {X && <div className="fx-2 even">
        <div className="panel"><div className="fx-h"><h2>Highest impact actions</h2><span className="sub">Achieved in this period</span></div><div className="imp-l">
          {X.top.slice(0, 6).map((r, i) => <div key={r.x.finding_id} className="click" onClick={() => open(r.x.finding_id)}><span className="r">{i + 1}</span>
            <span>{r.x.party || r.x.title}<span className="sub">{typeLabel(r.x.type)} · {stageOf(r.x) === "closed" ? (r.x.closed_reason || "closed") : "part payment received, still open"} · {fmtD(r.last, false)}</span></span>
            <span className="a" style={{ color: "var(--ok)" }}>{money(r.tot)}</span></div>)}
          {!X.top.length && <div className="sub">Nothing achieved in this period.</div>}</div></div>
        <div className="panel"><div className="fx-h"><h2>Highest recoveries from customers</h2><span className="sub">Payments seen in Tally</span></div><div className="imp-l">
          {X.rec.slice(0, 6).map((r, i) => <div key={r.party} className={r.id ? "click" : ""} onClick={() => r.id && open(r.id)}><span className="r">{i + 1}</span>
            <span>{r.party}<span className="sub">{r.n} payment{r.n > 1 ? "s" : ""} · {rem(byId.get(r.id ?? ""))} · last on {fmtD(r.last, false)}</span></span><span className="a">{money(r.amt)}</span></div>)}
          {!X.rec.length && <div className="sub">No customer payments seen in Tally in this period.</div>}</div></div>
      </div>}

      <div className="panel"><div className="fx-h"><h2>Impact by use case</h2><span className="sub">All actions to date · click a row to see its items</span></div>
        <div className="tbl"><table className="fx-t"><thead><tr><th>Use case</th><th>Outcome</th><th className="n">Found</th><th className="n">Potential</th><th className="n">Achieved</th><th style={{ width: "22%" }}>Achieved against potential</th><th className="n">Closed</th><th className="n">Still open</th></tr></thead><tbody>
          {ucs.map((u) => { const [ol, col] = OUT[u.metric] ?? ["Unclassified", "var(--faint)"], pc = u.pot ? Math.min(100, u.achE / u.pot * 100) : null;
            return <tr key={u.uc} className={`click ${f.uc === u.uc ? "on" : ""}`} onClick={() => { setF({ ...f, uc: f.uc === u.uc ? "" : u.uc }); setTimeout(() => document.getElementById("fxLedger")?.scrollIntoView({ block: "start", behavior: "smooth" }), 30); }}>
              <td><b>{ucName(u.uc)}</b><span className="sub">{groupLabel(u.uc)}</span></td><td><span className="fx-chip" style={{ "--mc": col } as React.CSSProperties}>{ol}</span></td>
              <td className="n">{money(u.stake)}</td><td className="n">{u.pot ? money(u.pot) : <span className="sub">no money target</span>}</td><td className="n" style={u.ach ? { color: "var(--ok)", fontWeight: 600 } : undefined}>{u.ach ? money(u.ach) : "—"}</td>
              <td>{pc != null ? <><Bar v={u.achE} mx={u.pot} col={col} /><span className="sub">{Math.round(pc)}% of the potential</span></> : u.closedStake ? <><Bar v={u.closedStake} mx={u.stake} col={col} /><span className="sub">{money(u.closedStake)} exposure closed</span></> : <span className="sub">risk and control check</span>}</td>
              <td className="n">{u.closed}/{u.n}</td><td className="n">{u.open ? money(u.open) : "—"}</td></tr>; })}
          {!ucs.length && <tr><td colSpan={8}><div className="empty">No actions yet.</div></td></tr>}</tbody></table></div></div>

      <div className="panel" id="fxLedger"><div className="fx-h"><h2>Evidence ledger</h2><span className="sub">{L.length} of {all.length} actions{fl.length ? ` · ${fl.join(" · ")}` : ""}</span>
        {fl.length > 0 && <button className="linkbtn" onClick={() => setF({ ...f, q: "", metric: "", uc: "", st: "", min: 0 })}>Clear filters</button>}
        <button className="btn sm" style={{ marginLeft: "auto" }} onClick={csv}><Icon name="download" />Download this view</button></div>
        <div className="fx-f">
          <input type="search" placeholder="Party or issue" aria-label="Search the ledger" value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} />
          <select aria-label="Outcome" value={f.metric} onChange={(e) => setF({ ...f, metric: e.target.value })}><option value="">All outcomes</option>{OUT_KEYS.map((k) => <option key={k} value={k}>{OUT[k]![0]}</option>)}</select>
          <select aria-label="Use case" value={f.uc} onChange={(e) => setF({ ...f, uc: e.target.value })}><option value="">All use cases</option>{ucs.map((u) => <option key={u.uc} value={u.uc}>{ucName(u.uc)}</option>)}</select>
          <select aria-label="Status" value={f.st} onChange={(e) => setF({ ...f, st: e.target.value })}><option value="">All statuses</option>{(Object.keys(ST_L) as (keyof typeof ST_L)[]).map((k) => <option key={k} value={k}>{ST_L[k]}</option>)}</select>
          <select aria-label="Amount at stake" value={f.min} onChange={(e) => setF({ ...f, min: Number(e.target.value) })}>{([[0, "Any amount"], [1e5, "₹1 L and above"], [1e6, "₹10 L and above"], [5e6, "₹50 L and above"]] as const).map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
          <select aria-label="Sort" value={f.sort} onChange={(e) => setF({ ...f, sort: e.target.value })}><option value="achieved">Most achieved</option><option value="amount">Largest at stake</option><option value="impact">Largest potential</option><option value="newest">Latest activity</option><option value="oldest">Open longest</option></select></div>
        {shown.length ? <div className="tbl"><table className="fx-t fx-led"><thead><tr><th>Party and issue</th><th>Use case</th><th className="n" title="Amount at stake when FlowIQ acted; underneath, what is open in Tally today">At stake</th><th className="n">Potential</th><th className="n">Achieved</th><th>Action and what changed in Tally</th><th>Status</th></tr></thead><tbody>
          {shown.map((r) => { const [ol, col] = OUT[metric(r.uc)] ?? ["Unclassified", "var(--faint)"], p = inP.get(r.id) ?? 0;
            return <tr key={r.id} className="click" onClick={() => open(r.id)}>
              <td><b>{r.party || `Internal: ${ucName(r.uc)}`}</b><span className="sub cl">{r.title}</span></td>
              <td>{ucName(r.uc)}<span className="fx-chip sm" style={{ "--mc": col } as React.CSSProperties}>{ol}</span></td>
              <td className="n">{money(r.stake)}{r.now != null && <span className="sub">{money(r.now)} today</span>}</td>
              <td className="n">{r.estd ? money(r.exp) : <span className="sub">{r.nocash ? "no money target" : "not estimated"}</span>}</td>
              <td className="n" style={r.ach ? { color: "var(--ok)", fontWeight: 600 } : undefined}>{r.ach ? money(r.ach) : "—"}{p > 0 && p !== r.ach && <span className="sub">{money(p)} in this period</span>}</td>
              <td><span className="sub cl" style={{ color: "var(--fg)" }}>{r.action}</span><span className="sub cl">{r.change}{r.fu ? ` · ${r.fu}` : ""}</span></td>
              <td><span className={`st ${ST_C[r.stage]}`}>{ST_L[r.stage]}</span><span className="sub">{r.days !== "" ? (r.stage === "Closed" ? `after ${r.days} day${r.days === 1 ? "" : "s"}` : `open ${r.days} day${r.days === 1 ? "" : "s"}`) : ""}</span></td></tr>; })}
        </tbody></table></div> : <div className="empty">Nothing matches these filters.</div>}
        {L.length > shown.length && <button className="btn sm" style={{ marginTop: 10 }} onClick={() => setF({ ...f, all: true })}>Show all {L.length}</button>}
        <p className="hint">Potential = what FlowIQ calculated each action can recover or save; risk and control checks have no money target and are left out of the %.
          Achieved counts only what a later Tally entry confirms{ws.figures?.outcome_metric?.realised_definition ? ` (${ws.figures.outcome_metric.realised_definition.replace(/\.$/, "")})` : ""}, capped at each action&apos;s potential for the %. Click any row for its finding, checks, evidence and history.</p></div>

      {X && <details className="panel fx-na"><summary><b>Activity in this period</b> <span className="sub">Tally entries, approvals, messages, replies and closures, day by day</span></summary><Activity D={D} from={range.from} to={range.to} /></details>}
    </section>
  );
}
