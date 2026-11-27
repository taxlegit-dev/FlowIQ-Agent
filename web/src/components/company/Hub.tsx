"use client";
/* The Action Hub: the top band (money at stake, the five stages) and the list of actions to approve, in follow-up and
   closed. There is no separate findings stage: every item here is an action FlowIQ prepared after its own review. */
import { useState, useTransition } from "react";
import { runNow } from "@/app/(app)/actions";
import { Icon } from "../shell/Icon";
import { AREA_HUE, GROUPS, JOB_LABEL, N, UC_SHORT, areaHue, daysOpen, fmtD, fuDue, groupLabel, groupOf, isBounced, money, stageOf, stepLabel, typeLabel, who, type Action, type Workspace } from "./model";
import { Av, type Job, type Props } from "./parts";

export type WS = { data?: Workspace; at: number; loading: boolean; error: string; reload: () => Promise<void> };

/** Where an action sits: a follow-up drafted from the rules waits with the first messages to approve. */
export const hubStage = (a: Action) => (stageOf(a) !== "closed" && fuDue(a) ? "approve" : stageOf(a));
/** The actionable items: every prepared or closed action except the ones the owner dismissed. */
export const live = (A: Action[]) => A.filter((a) => !a.dismissed);
/** Achieved so far (money confirmed in Tally, part payments included): the latest end-of-day figure, else the actions. */
export const achieved = (ws: Workspace) => {
  const d = ws.daily ?? [];
  return d.length ? N(d[d.length - 1]?.actions?.realised)
    : live(ws.actions).reduce((s, a) => s + (stageOf(a) === "closed" ? N(a.realised) : N(a.realised_so_far)), 0);
};

export function TopBar(p: Props & { title: string; active?: Job; lastDone?: Job; ws: WS }) {
  const [pending, start] = useTransition();
  const [msg, setMsg] = useState("");
  const a = p.active;
  const status = a
    ? <span className="st wait" title={a.sync === false ? "Re-check on the data already on the PC (no Tally fetch)" : "Full run: fetch from Tally, check, review, prepare actions"}>
        {a.mode === "actions" ? "Applying your decision" : a.mode === "evidence" ? "Reading new documents" : a.mode === "recheck" || a.sync === false ? "Re-checking" : "Running"} · {JOB_LABEL[a.status] ?? a.status}</span>
    : p.jobs[0]?.status === "failed" ? <span className="st err" title={p.jobs[0].error ?? ""}>Last run failed</span>
    : p.lastDone ? <span className="st closed">Up to date · {fmtD(p.lastDone.updated_at ?? p.lastDone.created_at)}</span> : <span className="st info">Never run</span>;
  return (
    <header className="topbar"><div className="in">
      <div className="crumb"><h1>{p.title}</h1><span>{p.company.tally_name}</span></div>
      {status}
      {p.ws.data && <button className="btn sm" disabled={p.ws.loading} onClick={() => void p.ws.reload()} title={p.ws.at ? `Read from the PC ${fmtD(new Date(p.ws.at).toISOString())}` : ""}>
        <Icon name="refresh" />{p.ws.loading ? "Reading…" : "Refresh"}</button>}
      {p.canApprove && p.company.has_agent && <button className="btn pri sm" disabled={pending || !!a} title="Fetch the latest from Tally, then check, review and prepare actions"
        onClick={() => start(async () => { const r = await runNow(p.company.id); setMsg(r.ok ? "" : r.error); })}>{a ? "Run in progress" : "Sync with Tally now"}</button>}
      {msg && <span className="err sub">{msg}</span>}
    </div></header>
  );
}


export function Hero({ ws, active, lastDone, onStage }: { ws: Workspace; active?: Job; lastDone?: Job; onStage: (k: string) => void }) {
  const A = live(ws.actions);
  const open = A.filter((a) => stageOf(a) !== "closed");
  const stake = open.reduce((s, a) => s + N(a.amount_at_stake), 0);
  const appr = A.filter((a) => hubStage(a) === "approve"), fu = A.filter((a) => hubStage(a) === "followup"), cl = A.filter((a) => hubStage(a) === "closed");
  const drafts = appr.filter((a) => fuDue(a)).length;
  const fg = ws.figures ?? {}, overdue = fg.receivables?.overdue, dso = fg.position?.dso;
  const ach = achieved(ws);
  // "Found" and "Acted on" add up the same actionable items the counts below show (dismissed items excluded), each at the
  // amount at stake when FlowIQ acted on it (or today's amount if not yet sent).
  const at0 = (a: Action) => (a.executed_at && N(a.amount_sent) ? N(a.amount_sent) : N(a.amount_at_stake));
  const idf = A.reduce((s, a) => s + at0(a), 0), act = A.filter((a) => a.executed_at).reduce((s, a) => s + at0(a), 0), mx = Math.max(idf, ach, 1);
  const synced = lastDone?.updated_at ?? lastDone?.created_at ?? ws.sync?.last_success ?? "";
  return (
    <section className="hero" aria-label="Where this company stands">
      <div className="hkpis">
        <div className="hx-l">
          <div className="hx-k">
            <span className={`live ${active ? "busy" : ""}`}><i />{active ? (active.mode === "actions" ? "Applying your decision" : active.mode === "recheck" ? "Re-checking your changes" : active.mode === "evidence" ? "Reading new documents" : "Run in progress") : "Live from Tally"}</span>
            <span>Synced {synced ? fmtD(synced) : "never"}</span>
            {fg.reporting_date && <span title="Every overdue day, ageing and DSO for this company is measured at this one date (Settings > Reporting date)">Figures as of {fmtD(fg.reporting_date, false)}</span>}
          </div>
          <button className="hx-big" onClick={() => onStage("impact")}>
            <span className="v">{money(stake)}</span>
            <span className="t">at stake in <b>{open.length} open issue{open.length === 1 ? "" : "s"}</b></span>
          </button>
          <div className="hx-read">
            <button className="hx-r" onClick={() => onStage("overview")}><span className="l">Overdue from customers</span><span className="v">{overdue != null ? money(overdue) : "—"}</span>
              <span className="s">{overdue == null ? (ws.figures ? "no bill-wise customer bills in Tally" : "worked out on the next run") : N(fg.receivables?.no_terms) ? `plus ${money(fg.receivables?.no_terms)} with no credit days in Tally` : "bill-wise from Tally, after unmatched receipts"}</span></button>
            <button className="hx-r" onClick={() => onStage("overview")}><span className="l">Days sales outstanding</span><span className="v">{dso != null ? `${Math.round(dso)} days` : "—"}</span>
              <span className="s">{dso != null ? "receivables against a year of billing" : ws.figures ? "needs customer billing in Tally" : "worked out on the next run"}</span></button>
            <button className="hx-r good" onClick={() => onStage("impact")}><span className="l">Achieved</span><span className="v">{money(ach)}</span><span className="s">confirmed in Tally</span></button>
          </div>
        </div>
        <div className="ribbon">
          <h3>Value so far</h3>
          <div className="rb-row"><span>Found</span><span className="rb-track"><i style={{ width: `${(idf / mx * 100).toFixed(1)}%` }} /></span><b>{money(idf)}</b></div>
          <div className="rb-row act"><span>Acted on</span><span className="rb-track"><i style={{ width: `${(act / mx * 100).toFixed(1)}%` }} /></span><b>{money(act)}</b></div>
          <div className="rb-row rel"><span>Achieved</span><span className="rb-track"><i style={{ width: `${(ach / mx * 100).toFixed(1)}%` }} /></span><b>{money(ach)}</b></div>
          <dl className="rb-defs">
            <div><dt>Found</dt><dd>Issues FlowIQ confirmed against the books</dd></div>
            <div><dt>Acted on</dt><dd>You approved it and it was sent</dd></div>
            <div><dt>Achieved</dt><dd>Money a later Tally entry confirms: a receipt, a reversal or a credit note</dd></div>
          </dl>
        </div>
      </div>
      <div className="flow">
        <button className="stage done" onClick={() => onStage("data")}><span className="k">Synced from Tally</span><span className="v">{synced ? fmtD(synced, false) : "Never"}</span>
          <span className="s">{ws.sync?.latest_voucher_date ? `last entry ${fmtD(ws.sync.latest_voucher_date, false)}` : "waiting for the first sync"}</span></button>
        <button className="stage" onClick={() => onStage("all")}><span className="k">Issues found</span><span className="v">{A.length}</span><span className="s">{open.length} open · {cl.length} closed</span></button>
        <button className={`stage ${appr.length ? "you" : "done"}`} onClick={() => onStage("approve")}><span className="k">Needs your approval</span><span className="v">{appr.length}</span>
          <span className="s">{appr.length - drafts} new · {drafts} reminder{drafts === 1 ? "" : "s"}</span></button>
        <button className="stage" onClick={() => onStage("followup")}><span className="k">In follow-up</span><span className="v">{fu.length}</span>
          <span className="s">{money(fu.reduce((s, a) => s + N(a.amount_at_stake), 0))} followed up</span></button>
        <button className="stage done" onClick={() => onStage("closed")}><span className="k">Closed</span><span className="v">{cl.length}</span><span className="s">resolved, confirmed in Tally</span></button>
      </div>
    </section>
  );
}

const HELP: Record<string, string> = {
  approve: "Actions FlowIQ prepared after checking each issue against your books, and reminders drafted from your follow-up rules. Nothing is sent until you open it, read the message and approve. Items marked Check first are ones FlowIQ's review was not sure about.",
  followup: "Sent and waiting for Tally to show the result (a receipt, a reversal, a credit note). FlowIQ drafts the next reminder when it falls due, pauses on a reply and closes the action by itself.",
  closed: "Closed actions and what each one achieved, as confirmed in Tally.",
  all: "Every issue FlowIQ found and confirmed, open and closed.",
};

export function Hub({ A, seg, setSeg, ucName, open, only }: {
  A: Action[]; seg: string; setSeg: (s: string) => void; ucName: (u: string) => string; open: (id: string) => void; only?: string[];
}) {
  const [area, setArea] = useState(""), [sub, setSub] = useState("");
  const pickArea = (x: string) => { setArea(x); setSub(""); };
  const base = live(A).filter((a) => !only || only.includes(a.use_case));
  const by = (k: string) => base.filter((a) => k === "all" || hubStage(a) === k)
    .sort((a, b) => Number(!!b.check && hubStage(b) === "approve") - Number(!!a.check && hubStage(a) === "approve") || N(b.amount_at_stake) - N(a.amount_at_stake));
  const segs: [string, string, "inbox" | "clock" | "checkc" | "list"][] = [["approve", "Needs your approval", "inbox"], ["followup", "In follow-up", "clock"],
    ["closed", "Closed", "checkc"], ["all", "All", "list"]];
  const g = seg || "approve";
  const rows = by(g);
  const subLabel = (u: string) => UC_SHORT[u] ?? ucName(u);
  const amt = (xs: Action[]) => xs.reduce((t, a) => t + N(a.amount_at_stake), 0);
  // the exposure map: every business area (or, inside one area, its checks), with how many items and how much money
  const groups = only ? [] : GROUPS.map((x) => ({ key: x.key, label: x.label, items: rows.filter((a) => groupOf(a.use_case) === x.key) }))
    .concat(rows.some((a) => groupOf(a.use_case) === "more") ? [{ key: "more", label: "More checks", items: rows.filter((a) => groupOf(a.use_case) === "more") }] : []);
  const inArea = rows.filter((a) => only || !area || groupOf(a.use_case) === area);
  const subs = [...new Set(inArea.map((a) => a.use_case))].sort((x, y) => amt(inArea.filter((a) => a.use_case === y)) - amt(inArea.filter((a) => a.use_case === x)));
  const shown = inArea.filter((a) => !sub || a.use_case === sub);
  const mxA = Math.max(1, ...groups.map((x) => amt(x.items)), ...subs.map((u) => amt(inArea.filter((a) => a.use_case === u))));
  const mxRow = Math.max(0, ...shown.map((a) => N(a.amount_at_stake)));
  const scope = sub ? subLabel(sub) : area ? groups.find((x) => x.key === area)?.label ?? "" : only ? "this area" : "all areas";
  const clear = groups.filter((x) => !x.items.length && x.key !== area);
  const Xm = ({ on, onClick, name, dot, n, money: m, bar, cls }: { on: boolean; onClick: () => void; name: string; dot?: string; n: number; money: number; bar?: number; cls?: string }) => (
    <button className={`xm ${cls ?? ""} ${n ? "" : "empty0"}`} aria-pressed={on} onClick={onClick}>
      <span className="n">{dot ? <i style={{ background: dot }} /> : cls === "all" ? <Icon name="grid" /> : null}{name}</span>
      <span className="c"><b>{n}</b>{m ? ` · ${money(m)}` : ""}</span>
      {bar != null && <span className="bar"><i style={{ width: `${Math.min(100, bar * 100).toFixed(1)}%` }} /></span>}
    </button>);
  return (
    <section style={{ display: "grid", gap: 12 }}>
      <div className="qhead">
        <div className="segtabs" role="tablist">{segs.map(([k, l, ic]) => (
          <button key={k} className="seg" aria-pressed={g === k} onClick={() => { setSeg(k); pickArea(""); }}><Icon name={ic} />{l}<span className="n">{by(k).length}</span></button>))}</div>
        <span className="qsum"><b>{shown.length}</b> item{shown.length === 1 ? "" : "s"} · <b>{money(amt(shown))}</b> · {scope} · {g === "approve" ? "highest priority first" : "largest first"}</span>
      </div>
      <p className="hint" style={{ margin: 0 }}>{HELP[g]}</p>
      <div className="ws2">
        <aside className="xmapw"><div className="xmap">
          <h3>Exposure map <span>{({ approve: "needs approval", followup: "in follow-up", closed: "closed", all: "all issues" } as Record<string, string>)[g]}</span></h3>
          {!only ? <>
            <Xm cls="all" on={!area} onClick={() => pickArea("")} name="All areas" n={rows.length} money={amt(rows)} bar={rows.length ? 1 : 0} />
            {groups.map((x) => (!x.items.length && area !== x.key) ? null : <div key={x.key} style={{ display: "contents" }}>
              <Xm on={area === x.key && !sub} onClick={() => pickArea(area === x.key ? "" : x.key)} name={x.label} dot={AREA_HUE[x.key]} n={x.items.length} money={amt(x.items)} bar={amt(x.items) / mxA} />
              {area === x.key && subs.map((u) => { const it = inArea.filter((a) => a.use_case === u);
                return <Xm key={u} cls="sub" on={sub === u} onClick={() => setSub(sub === u ? "" : u)} name={subLabel(u)} n={it.length} money={amt(it)} />; })}
            </div>)}
            {clear.length > 0 && <p className="hint" style={{ padding: "6px 10px 0" }}>Clear: {clear.map((x) => x.label).join(", ")}</p>}
          </> : <>
            <Xm cls="all" on={!sub} onClick={() => setSub("")} name="All checks" n={inArea.length} money={amt(inArea)} bar={inArea.length ? 1 : 0} />
            {subs.map((u) => { const it = inArea.filter((a) => a.use_case === u);
              return <Xm key={u} on={sub === u} onClick={() => setSub(sub === u ? "" : u)} name={subLabel(u)} dot={areaHue(u)} n={it.length} money={amt(it)} bar={amt(it) / mxA} />; })}
            {!subs.length && <p className="hint" style={{ padding: "6px 10px 0" }}>Nothing here.</p>}
          </>}
        </div></aside>
        <div className="queue">
          {shown.length ? <div className="alist">{shown.map((a) => <ActionRow key={a.finding_id} a={a} ucName={ucName} mx={mxRow} onOpen={() => open(a.finding_id)} />)}</div>
            : <div className="empty">{g === "approve" ? "Nothing waiting for your approval. New items appear here after the next sync." : g === "followup" ? "Nothing in follow-up. Actions appear here once you approve and send them." : g === "closed" ? "Nothing closed yet. An action closes by itself when Tally shows what it asked for." : "No issues found."}</div>}
        </div>
      </div>
    </section>
  );
}

export function ActionRow({ a, ucName, onOpen, mx }: { a: Action; ucName: (u: string) => string; onOpen: () => void; mx?: number }) {
  const st = stageOf(a);
  const noAddr = a.recipients.some((r) => r.kind === "party" && !r.address) || (a.recipients.length > 0 && a.recipients.every((r) => !r.address));
  const c = a.comm, due = fuDue(a);
  const next = due ? (c!.draft!.missing.length ? <span className="nextlbl stop">{stepLabel(c!.draft!.step)} needs a contact</span>
                                              : <span className="nextlbl go">Approve {stepLabel(c!.draft!.step).toLowerCase()}</span>)
    : st === "approve" ? (noAddr ? <span className="nextlbl stop">Needs a contact</span> : <span className="nextlbl go">Review</span>)
    : st === "followup" ? <span className="nextlbl wait" title={c?.next_action}>{c?.state_label || `Sent ${fmtD(a.executed_at, false)} · waiting`}</span>
    : <span className="nextlbl done">Closed{N(a.realised) ? ` · ${money(a.realised)}` : ""}</span>;
  const age = st === "closed" ? null : daysOpen(a.first_seen || a.executed_at);
  const amt = N(a.amount_at_stake), top = Math.max(mx ?? 0, amt, 1);
  return (
    <button className={`arow sev-${a.severity || "low"}`} onClick={onOpen} aria-label={`Open ${who(a)}`}>
      <Av name={who(a)} color={areaHue(a.use_case)} />
      <div style={{ minWidth: 0 }}>
        <div className="who">{who(a)} <span className={`sev ${a.severity || "low"}`}>{a.severity || "low"}</span></div>
        <div className="meta"><span>{ucName(a.use_case)}</span>
          {age != null && <><i className="dotsep" /><span>{age ? `open ${age} day${age === 1 ? "" : "s"}` : "new today"}</span></>}
          <i className="dotsep" /><span>{groupLabel(a.use_case)}</span></div>
        <div className="what"><em>{due ? `${stepLabel(c!.draft!.step)} · ${c!.draft!.tone}` : typeLabel(a.type)}</em> · {a.reason || a.title}</div>
        {(noAddr || a.needs_info || a.whatsapp || c?.replied || c?.escalated || isBounced(a.delivery) || c?.bounced || (a.check && st === "approve") || N(a.realised_so_far) > 0) && <div className="flags">
          {a.check && st === "approve" && <span className="st wait" title={a.check_reason}>Check first</span>}
          {noAddr && st === "approve" && !due && <span className="st err">No email address on file</span>}
          {c && c.messages_sent > 0 && <span className="st info">{c.messages_sent} sent · {c.reminders_sent} of {c.max_reminders} reminders</span>}
          {c?.last_reply && <span className="st wait">{c.last_reply.label}</span>}
          {c?.escalated && <span className="st err">Escalated</span>}
          {(isBounced(a.delivery) || c?.bounced) && <span className="st err">Email not delivered</span>}
          {N(a.realised_so_far) > 0 && st !== "closed" && <span className="st closed">{money(a.realised_so_far)} received</span>}
          {a.needs_info && <span className="st info">{a.needs_info}</span>}
          {a.whatsapp && <span className="st wait">WhatsApp {String(a.whatsapp.status).toLowerCase()}</span>}</div>}
      </div>
      <div className="amt">{amt ? <><b>{money(amt)}</b><span className="mb"><i style={{ width: `${Math.max(3, amt / top * 100).toFixed(1)}%` }} /></span><small>at stake</small></> : <small>No amount</small>}</div>
      <div className="next">{next}</div>
    </button>
  );
}

