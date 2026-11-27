"use client";
/* Shared pieces of the company page: the action case file with its follow-ups, use cases, report downloads and the
   company's team and reporting date. Moved here unchanged from CompanyClient, except where noted. */
import { useEffect, useRef, useState, useTransition } from "react";
import { approve, decide, downloadReport, runNow, saveTeam, setAllUseCases, setUseCase, view, type Result } from "@/app/(app)/actions";
import type { UseCase } from "@/lib/catalogue";
import { Icon } from "../shell/Icon";
import { cached, keep } from "./cache";
import {
  AREA, N, areaHue, avColor, daysOpen, fmtD, fuDue, groupLabel, initials, isBounced, money, stageOf, stepLabel, typeLabel, who,
  type Action, type Comm, type TeamRole,
} from "./model";

export type Company = { id: string; tally_name: string; enabled: boolean; preview_only: boolean; run_time: string; timezone: string; tally_write: boolean; has_agent: boolean };
export type Job = { id: string; mode: string; status: string; sync?: boolean; summary: Record<string, unknown>; error: string | null; created_at: string; updated_at?: string };
export type Policy = { min_confidence: number; drop_amount: number };
export type Props = { company: Company; jobs: Job[]; role: string; canApprove: boolean; isOwner: boolean; useCases: (UseCase & { active: boolean })[]; policy: Policy };

export function toast(msg: string) {
  const el = document.createElement("div"); el.className = "toast"; el.textContent = msg;
  document.body.appendChild(el); setTimeout(() => el.remove(), 4200);
}


export function Av({ name, color }: { name: string; color?: string }) { return <span className="mono-av" style={{ background: color ?? avColor(name) }} aria-hidden="true">{initials(name)}</span>; }


export function Stepper({ at }: { at: number }) {
  const S = ["Found", "Your decision", "Sent, following up", "Closed in Tally"];
  return <div className="stepper">{S.map((s, i) => <div key={s} className={i < at ? "on" : i === at ? "cur" : ""}>{s}</div>)}</div>;
}


export function useEsc(fn: () => void) {
  const ref = useRef(fn); ref.current = fn;
  useEffect(() => { const h = (e: KeyboardEvent) => { if (e.key === "Escape") ref.current(); }; window.addEventListener("keydown", h); return () => window.removeEventListener("keydown", h); }, []);
}


/** One recipient: the name, and under it the address (or that none is on file). */
function Person({ r }: { r: { name: string; address: string; role: string } }) {
  return <span className="pp"><b>{r.name || r.role}</b>{r.address ? <span>{r.address}</span> : <span className="err">No email on file</span>}</span>;
}

/** "Why this was raised": the issue in one line, the specifics under it, four key facts, and FlowIQ's review in one sentence
    (the full note one click away). Nothing is dropped: every detail is still there, only the order and the weight change. */
function WhyRaised({ a, open }: { a: Action; open: boolean }) {
  const [more, setMore] = useState(false);
  const sev = (a.severity || "low").toLowerCase();
  const age = open ? daysOpen(a.first_seen) : null;
  const ev = a.evidence?.label ?? "";
  const evBad = /missing|not found|needs/i.test(ev) || a.evidence?.state === "missing";
  const rv = (a.review?.reason ?? "").replace(/^kept\s*-\s*/i, "").trim();
  const first = rv.match(/^.*?[.!?](?=\s|$)/)?.[0] ?? rv;
  const rest = rv.slice(first.length).trim();
  const kept = !a.review?.decision || a.review.decision === "keep";
  return (
    <div className="why2">
      <div className="why2-head">
        <b>{a.reason || a.title}</b>
        {a.reason && a.title && a.title !== a.reason && <span>{a.title}</span>}
      </div>
      <dl className="why2-facts">
        <div><dt>Severity</dt><dd><span className={`sev ${sev}`}>{sev}</span></dd></div>
        <div><dt>{open ? "Open for" : "Found on"}</dt><dd>{age != null ? `${age} day${age === 1 ? "" : "s"}` : a.first_seen ? fmtD(a.first_seen, false) : "—"}
          {age != null && a.first_seen && <small>since {fmtD(a.first_seen, false)}</small>}</dd></div>
        {N(a.expected_impact) > 0 ? <div><dt>Expected impact</dt><dd>{money(a.expected_impact)}</dd></div>
          : <div><dt>Area</dt><dd>{groupLabel(a.use_case)}</dd></div>}
        <div><dt>Evidence</dt><dd className={evBad ? "bad" : ev ? "good" : ""}>{ev ? ev.replace(/^evidence\s+/i, "").replace(/^./, (c) => c.toUpperCase()) : "Books only"}</dd></div>
      </dl>
      {rv && <div className={`why2-review ${kept ? "" : "warn"}`}>
        <span className="why2-badge">{kept ? "✓ Confirmed by FlowIQ review" : "FlowIQ review"}</span>
        <p>{first}{rest && !more && <> <button className="linkbtn" onClick={() => setMore(true)}>Full note</button></>}</p>
        {rest && more && <p className="why2-rest">{rest} <button className="linkbtn" onClick={() => setMore(false)}>Less</button></p>}
      </div>}
    </div>
  );
}

export function ActionDrawer({ a, company, canApprove, ucName, onClose, onDone }: {
  a: Action; company: Company; canApprove: boolean; ucName: (u: string) => string; onClose: () => void; onDone: () => void;
}) {
  const [why, setWhy] = useState("");
  const [dismissing, setDismissing] = useState(false);
  const [subject, setSubject] = useState(a.subject);
  const [body, setBody] = useState(a.body);
  const [msg, setMsg] = useState("");
  const [pending, start] = useTransition();
  const [tally, setTally] = useState({ op: "set_credit_limit" as "set_credit_limit" | "reverse_voucher", ledger: a.party || "", new_limit: "", voucher_key: "" });
  useEsc(onClose);
  const st = stageOf(a);
  const to = a.recipients.map((r) => r.address).filter(Boolean);
  const noAddr = a.recipients.filter((r) => !r.address).map((r) => r.name || r.role);
  const canSend = canApprove && st === "approve" && !company.preview_only && to.length > 0;
  const run = (channel: "email" | "whatsapp" | "tally") => {
    const what = channel === "email" ? `Send this email to ${to.join(", ")}?` : channel === "whatsapp" ? "Send the WhatsApp payment reminder to this customer?" : "Post this entry in TallyPrime?";
    if (!confirm(what)) return;
    start(async () => {
      const r = await approve(company.id, {
        finding_id: a.finding_id, channel, ...(channel === "email" ? { subject, body } : {}),
        ...(channel === "tally" ? { tally: { op: tally.op, params: tally.op === "set_credit_limit" ? { ledger: tally.ledger, new_limit: tally.new_limit } : { voucher_key: tally.voucher_key } } } : {}),
      });
      if (!r.ok) return setMsg(r.error);
      toast(channel === "email" ? "Sent. It closes by itself when Tally shows the result." : "Done.");
      onDone();
    });
  };
  return (
    <>
      <div className="scrim" onClick={onClose} />
      <aside className="drawer" role="dialog" aria-label={who(a)}>
        <div className="cf-top">
          <div className={`cf-band sev-${a.severity || "low"}`}>
            <Av name={who(a)} color={areaHue(a.use_case)} />
            <div><span className="area">{ucName(a.use_case)} · {st === "approve" ? (a.check ? "Check first" : "Ready for you") : st === "followup" ? "Sent, following up" : "Closed"}</span><h2>{who(a)}</h2></div>
            <div className="cf-amt"><b>{N(a.amount_at_stake) ? money(a.amount_at_stake) : "—"}</b><span>at stake</span></div>
          </div>
          <Stepper at={st === "approve" ? 1 : st === "followup" ? 2 : 3} />
          <button className="cf-x" onClick={onClose} aria-label="Close">✕</button>
        </div>
        <div className="dbody">
          {st === "followup" && !isBounced(a.delivery) && <div className="dstate wait"><b>Sent {fmtD(a.executed_at)}{a.delivery && a.delivery !== "Sent" ? ` · ${a.delivery}` : ""}.</b> It closes by itself when Tally shows: {a.closure}</div>}
          {st === "followup" && isBounced(a.delivery) && <div className="dstate bad"><b>The email of {fmtD(a.executed_at)} was not delivered: {a.delivery}.</b> Correct the address
            (a party&apos;s comes from Tally or the contact sheet and is picked up at the next sync; your team&apos;s from Settings &gt; Your team), then send it again.
            {canApprove && !company.preview_only && <div className="btns"><button className="btn pri sm" disabled={pending || !to.length} onClick={() => run("email")}>Send again{to.length ? ` to ${to.join(", ")}` : ""}</button></div>}</div>}
          {st === "closed" && <div className="dstate ok"><b>Closed{a.closed_on ? ` on ${fmtD(a.closed_on, false)}` : ""}.</b> {a.closed_reason}{N(a.realised) ? ` · ${money(a.realised)} achieved` : ""}</div>}
          {a.check && st === "approve" && <div className="dstate you"><b>Check first.</b> {(a.check_reason ?? "").replace(/^Check first - /, "")}
            <div className="hint">FlowIQ found this issue but its review is not sure it is real. Read the evidence below, then send the action, or dismiss it with your reason.</div></div>}
          {st === "approve" && noAddr.length > 0 && <div className="dstate bad"><b>No email address on file for {noAddr.join(", ")}.</b> Add it to the party&apos;s ledger in Tally (or the contact sheet on the PC); it is picked up at the next sync. Until then this cannot be sent.</div>}
          <div className="dsec"><h3>Why this was raised</h3><WhyRaised a={a} open={st !== "closed"} /></div>
          <div className="dsec"><h3>{st === "approve" ? "When you approve" : "What was done"}</h3>
            <div className="plan">
              <div><span>Action</span><b className="pv">{typeLabel(a.type)}</b></div>
              <div><span>Goes to, by email</span>
                <div className="plan-to">
                  {a.recipients.length ? a.recipients.map((r) => <Person key={"t" + r.name + r.address} r={r} />) : <span className="pp-none">No recipient</span>}
                  {a.cc.length > 0 && <><span className="pp-label">Copy</span>{a.cc.map((r) => <Person key={"c" + r.name + r.address} r={r} />)}</>}
                </div></div>
              {a.after && <div><span>Then</span>{a.after}</div>}
              {a.closure && <div><span>Closes by itself when</span>{a.closure.replace(/^./, (c) => c.toUpperCase())}</div>}
              {a.needs_info && <div className="wide warn">{a.needs_info}</div>}
            </div></div>
          <div className="dsec"><h3>{st === "approve" ? "Message" : "Message sent"}</h3>
            <div className="mail"><input aria-label="Subject" value={subject} onChange={(e) => setSubject(e.target.value)} readOnly={!canSend} />
              <textarea aria-label="Message" value={body} onChange={(e) => setBody(e.target.value)} readOnly={!canSend} /></div>
            {canSend && <p className="hint">You can edit the text. What you see is what is sent.</p>}</div>
          {a.comm && <FollowUps a={a} c={a.comm} company={company} canApprove={canApprove} onDone={onDone} />}
          {a.investigation.length > 0 && <details className="more"><summary>Checks, evidence and history ({a.investigation.length})</summary>
            <div className="checklist">{a.investigation.map((x, i) => <div key={i}><span className={`ev ${/missing/i.test(x.source) ? "missing" : "real"}`}>{/missing/i.test(x.source) ? "Missing" : "Books"}</span> <b>{x.check}:</b> {x.result}</div>)}</div></details>}
          {canApprove && company.tally_write && !company.preview_only && st !== "closed" && (
            <details className="more"><summary>Tally entry (switched on for this company)</summary>
              <div className="row">
                <select value={tally.op} onChange={(e) => setTally({ ...tally, op: e.target.value as typeof tally.op })}>
                  <option value="set_credit_limit">Set credit limit</option><option value="reverse_voucher">Reverse a duplicate voucher</option></select>
                {tally.op === "set_credit_limit" ? <>
                  <input placeholder="Ledger name exactly as in Tally" value={tally.ledger} onChange={(e) => setTally({ ...tally, ledger: e.target.value })} />
                  <input placeholder="New limit (₹)" inputMode="decimal" value={tally.new_limit} onChange={(e) => setTally({ ...tally, new_limit: e.target.value })} />
                </> : <input placeholder="Voucher key from the issue" value={tally.voucher_key} onChange={(e) => setTally({ ...tally, voucher_key: e.target.value })} />}
                <button className="btn" disabled={pending} onClick={() => run("tally")}>Approve and post in Tally</button>
              </div></details>)}
          {dismissing && <div className="dsec"><h3>Not an issue?</h3>
            <label htmlFor="dwhy">What did you check? <span className="sub">(kept with the decision; the issue will not come back unless it changes)</span></label>
            <textarea id="dwhy" style={{ minHeight: 70 }} value={why} onChange={(e) => setWhy(e.target.value)}
              placeholder="e.g. Checked the bank statement: the second payment was returned on 12 Nov" />
            <div className="btns"><button className="btn" disabled={pending || why.trim().length < 12} onClick={() => start(async () => {
              const r = await decide(company.id, a.finding_id, "drop", why);
              if (!r.ok) return setMsg(r.error);
              toast("Dismissed with your reason. It leaves the Action Hub in a moment."); onDone();
            })}>{pending ? "Saving…" : "Dismiss this action"}</button>
              <button className="btn" onClick={() => setDismissing(false)}>Cancel</button>
              {why.trim().length < 12 && <span className="sub">Write at least 12 characters.</span>}</div></div>}
          {msg && <p className="err">{msg}</p>}
        </div>
        <div className="dact">
          {st === "approve" && canApprove && <button className="btn pri" disabled={pending || !canSend} onClick={() => run("email")}
            title={!to.length ? "No email address on file" : company.preview_only ? "Preview only" : ""}>{pending ? "Sending…" : "Approve and send"}</button>}
          {st === "approve" && canApprove && a.type === "reminder" && <button className="btn" disabled={pending || company.preview_only} onClick={() => run("whatsapp")}>Send WhatsApp reminder</button>}
          {st === "approve" && canApprove && !dismissing && <button className="btn" onClick={() => setDismissing(true)} title="Dismiss with your reason if this is not a real issue">Not an issue</button>}
          <button className="btn" onClick={onClose}>{st === "approve" ? "Not now" : "Close"}</button>
        </div>
      </aside>
    </>
  );
}


export const EV_LABEL: Record<string, string> = { approval: "Approved", email: "Email sent", whatsapp: "WhatsApp sent", escalation: "Escalated", reply: "Reply",
  tally: "Seen in Tally", closed: "Closed" };
export function FollowUps({ a, c, company, canApprove, onDone }: { a: Action; c: Comm; company: Company; canApprove: boolean; onDone: () => void }) {
  const d = c.draft;
  const [subject, setSubject] = useState(d?.subject ?? "");
  const [body, setBody] = useState(d?.body ?? "");
  const [msg, setMsg] = useState("");
  const [pending, start] = useTransition();
  useEffect(() => { setSubject(d?.subject ?? ""); setBody(d?.body ?? ""); }, [d?.subject, d?.body]);
  const due = fuDue(a) && d;
  const to = (d?.to ?? []).filter((t) => t.address);
  const send = () => {
    if (!d || !confirm(`Send ${stepLabel(d.step).toLowerCase()} (${d.tone}) to ${to.map((t) => t.address).join(", ")}${d.whatsapp ? " and on WhatsApp" : ""}?`)) return;
    start(async () => {
      const r = await approve(company.id, { finding_id: a.finding_id, channel: "followup", step: d.step,
        ...(subject !== d.subject ? { subject } : {}), ...(body !== d.body ? { body } : {}) });
      if (!r.ok) return setMsg(r.error);
      const x = r.data as { whatsapp?: boolean; recheck?: string };
      toast(`${stepLabel(d.step)} sent${x.whatsapp === false ? " (WhatsApp failed)" : x.whatsapp ? " with WhatsApp" : ""}. ` +
        "The next step appears here in a few seconds.");
      onDone();
    });
  };
  const who_ = (xs: { name: string; address: string }[]) => xs.map((t) => <span key={t.name + t.address}>{t.name} {t.address ? <span className="mono sub">{t.address}</span> : <b className="err">no email on file</b>}</span>);
  return (
    <div className="dsec"><h3>Follow-ups <span className="sub">{c.group_name}</span></h3>
      <div className={`dstate ${due ? "you" : c.state === "closed" ? "ok" : c.state === "replied_review" || c.escalated ? "bad" : "wait"}`}>
        <b>{c.state_label}.</b> {c.next_action}{c.next_date && !due ? ` (${fmtD(c.next_date, false)})` : ""}
        <div className="sub">{c.messages_sent} message{c.messages_sent === 1 ? "" : "s"} sent · {c.reminders_sent} of {c.max_reminders} reminders{c.replied ? " · reply received" : " · no reply yet"}{c.escalated ? " · escalated" : ""}</div>
      </div>
      {due && <div className="fu-draft">
        <div className="facts"><span><b>{stepLabel(d.step)}</b> · {d.tone}</span><span>Due {fmtD(d.due, false)}</span>{d.whatsapp && <span>Also on WhatsApp</span>}</div>
        <ul className="dlist"><li>To {who_(d.to)}{d.cc.length ? <> · copy to {who_(d.cc)}</> : null}</li></ul>
        {d.missing.length > 0 && <div className="dstate bad"><b>No email address for {d.missing.join(", ")}.</b> A party&apos;s address comes from Tally or the contact sheet on the PC; your team&apos;s from <b>Settings &gt; Your team</b>.</div>}
        <div className="mail"><input aria-label="Follow-up subject" value={subject} onChange={(e) => setSubject(e.target.value)} readOnly={!canApprove || company.preview_only} />
          <textarea aria-label="Follow-up message" value={body} onChange={(e) => setBody(e.target.value)} readOnly={!canApprove || company.preview_only} /></div>
        {canApprove && <div className="btns"><button className="btn pri" disabled={pending || !to.length || company.preview_only} onClick={send}>
          {pending ? "Sending…" : `Approve and send ${stepLabel(d.step).toLowerCase()}`}</button>
          <span className="sub">The wording comes from the message templates and the timing from the follow-up rules (Rules &gt; Follow-up).</span></div>}
        {msg && <p className="err">{msg}</p>}
      </div>}
      {c.events.length > 0 && <details className="more" open={!due}><summary>Communication history ({c.events.length})</summary>
        <ol className="timeline">{c.events.slice().reverse().map((e, i) => (
          <li key={i} className={`tl-${e.kind}`}>
            <span className="tl-when">{fmtD(e.at)}</span>
            <span className="tl-what"><b>{e.kind === "reply" ? (e.label || "Reply") : EV_LABEL[e.kind] ?? e.kind}</b>
              {e.step !== undefined && e.kind !== "reply" && e.kind !== "approval" ? ` · ${stepLabel(e.step)}` : ""}{e.tone ? ` · ${e.tone}` : ""}
              {e.by ? ` · by ${e.by}` : ""}{e.from ? ` · from ${e.from}` : ""}{e.amount ? ` · ${money(e.amount)}` : ""}{e.status && e.status !== "Sent" ? ` · ${e.status}` : ""}</span>
            {(e.subject || e.text) && <span className="tl-txt">{e.subject || e.text}{e.promise_date ? ` (by ${fmtD(e.promise_date, false)})` : ""}</span>}
            {e.body && <details><summary className="sub">Message</summary><pre className="tl-body">{e.body}</pre></details>}
          </li>))}</ol></details>}
    </div>
  );
}


export function missingText(s: { missing?: unknown; review?: string; note?: string }) {
  const parts: string[] = [];
  const m = s.missing as { message?: string; count?: number } | string | unknown[] | undefined;
  if (typeof m === "string") parts.push(m);
  else if (Array.isArray(m)) m.forEach((x) => typeof x === "string" ? parts.push(x) : (x as { label?: string })?.label && parts.push(String((x as { label?: string }).label)));
  else if (m && typeof m === "object" && (m as { message?: string }).message) parts.push(String((m as { message?: string }).message) + ((m as { count?: number }).count ? ` (${(m as { count?: number }).count})` : ""));
  if (typeof s.review === "string" && /missing/i.test(s.review)) parts.push(s.review);
  return [...new Set(parts)].join(" · ");
}
export function RecheckApplicability({ companyId }: { companyId: string }) {
  const [pending, start] = useTransition(); const [msg, setMsg] = useState("");
  return <div className="btns"><button className="btn sm" disabled={pending} onClick={() => start(async () => { const r = await runNow(companyId, "profile"); setMsg(r.ok ? "Started." : r.error); })}>Re-check applicability</button>{msg && <span className="sub">{msg}</span>}</div>;
}


export function UseCasesView(p: Props) {
  const [state, setState] = useState(Object.fromEntries(p.useCases.map((u) => [u.id, u.active])));
  const [msg, setMsg] = useState("");
  const [pending, start] = useTransition();
  const cats = [...new Set(p.useCases.map((u) => u.category))];
  const n = Object.values(state).filter(Boolean).length;
  const after = (r: Result<{ recheck?: string }>) => {
    if (!r.ok) return setMsg(r.error);
    setMsg(r.data.recheck === "not_started" ? "Saved. It applies from the next run." : "Saved. FlowIQ is re-checking now on the data already on the PC - results in a minute or two.");
  };
  return (
    <section style={{ display: "grid", gap: 14 }}>
      <div className="pagehd"><div><h2>Use cases</h2><p className="hint">All {p.useCases.length} use cases are available. Switch on the ones that fit this business ({n} on). Each company keeps its own selection.</p></div>
        {p.isOwner && <div className="btns">
          <button className="btn sm" disabled={pending} onClick={() => start(async () => { const r = await setAllUseCases(p.company.id, true); if (r.ok) setState(Object.fromEntries(p.useCases.map((u) => [u.id, true]))); after(r); })}>Switch all on</button>
          <button className="btn sm" disabled={pending} onClick={() => start(async () => { const r = await setAllUseCases(p.company.id, false); if (r.ok) setState(Object.fromEntries(p.useCases.map((u) => [u.id, false]))); after(r); })}>Switch all off</button></div>}</div>
      {msg && <div className={`notice ${/Saved/.test(msg) ? "" : "bad"}`}><span>{msg}</span></div>}
      {cats.map((cat) => (
        <div key={cat} style={{ display: "grid", gap: 8 }}><h3>{AREA[cat] ?? cat} <span className="sub">{p.useCases.filter((u) => u.category === cat && state[u.id]).length} of {p.useCases.filter((u) => u.category === cat).length} on</span></h3>
          <div className="ucgrid">{p.useCases.filter((u) => u.category === cat).map((u) => (
            <div key={u.id} className={`uccard ${state[u.id] ? "on" : ""}`}>
              <b>{u.name}</b>
              <button className="tg" role="switch" aria-checked={!!state[u.id]} aria-label={`${u.name} ${state[u.id] ? "on" : "off"}`} disabled={!p.isOwner || pending}
                onClick={() => { const on = !state[u.id]; start(async () => { const r = await setUseCase(p.company.id, u.id, on); if (r.ok) setState((s) => ({ ...s, [u.id]: on })); after(r); }); }} />
              <span className="sub">{u.summary} <span className="mono">{u.id}</span></span>
            </div>))}</div></div>))}
    </section>
  );
}


export type ReportFile = { path: string; bytes: number; modified: string };
export function ReportsView({ companyId, hasAgent, version }: { companyId: string; hasAgent: boolean; version: number | null }) {
  const ck = `reports:${companyId}`;
  const [files, setFiles] = useState<ReportFile[] | null>(() => cached<ReportFile[]>(ck, version) ?? null);
  const [man, setMan] = useState<Record<string, { covers?: string; built_at?: string; ok?: boolean; error?: string }>>({});
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState("");
  useEffect(() => {        // read the list from the PC on the first visit, or when this company changed since
    if (!hasAgent) return;
    const c = cached<ReportFile[]>(ck, version);
    if (c) { setFiles(c); return; }
    void (async () => {
      const r = (await view(companyId, "reports")) as Result<{ files: ReportFile[] }>;
      if (r.ok) { keep(ck, version, r.data.files); setFiles(r.data.files); } else setMsg(r.error);
    })();
  }, [companyId, hasAgent, ck, version]);
  useEffect(() => {        // what each report covers (reports/download/manifest.json, written by the daily run)
    if (!files?.some((f) => f.path === "download/manifest.json")) return;
    void (async () => {
      const r = await downloadReport(companyId, "download/manifest.json");
      if (!r.ok) return;
      try { const j = JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(r.data.b64), (ch) => ch.charCodeAt(0)))) as { reports?: { id: string; covers?: string; built_at?: string; ok?: boolean; error?: string }[] };
        setMan(Object.fromEntries((j.reports ?? []).map((x) => [x.id, x]))); } catch { /* the cards still work without it */ }
    })();
  }, [files, companyId]);
  const get = async (path: string) => {
    setBusy(path); setMsg("");
    const r = await downloadReport(companyId, path);
    setBusy("");
    if (!r.ok) return setMsg(r.error);
    const bin = Uint8Array.from(atob(r.data.b64), (ch) => ch.charCodeAt(0));
    const url = URL.createObjectURL(new Blob([bin]));
    Object.assign(document.createElement("a"), { href: url, download: r.data.name }).click();
    URL.revokeObjectURL(url);
  };
  const byPath = new Map((files ?? []).map((f) => [f.path, f]));
  const R = (id: string, ext: string, label: string) => {
    const f = byPath.get(`download/${id}.${ext}`), m = man[id], ok = !!f && m?.ok !== false;
    return { id, label, f, ok, ext, note: ok ? (m?.covers ? `Covers ${m.covers}` : f ? `Made ${fmtD(f.modified)}` : "") : m?.error ? "Not built at the last run" : "Built at the next daily run" };
  };
  const FAM: { key: string; icon: "report" | "checkc" | "trend"; title: string; desc: string; items: ReturnType<typeof R>[] }[] = [
    { key: "mis", icon: "report", title: "MIS reports", desc: "The management information pack: position, receivables and payables, cash, open issues and what changed, for the day, the week or the month.",
      items: [R("mis_daily", "pdf", "Daily"), R("mis_weekly", "pdf", "Weekly"), R("mis_monthly", "pdf", "Monthly")] },
    { key: "action", icon: "checkc", title: "Action reports", desc: "What FlowIQ did: every action approved, the messages and follow-ups sent, the replies and the Tally confirmations. The Excel versions list every open item to act on.",
      items: [R("action_report_weekly", "pdf", "Weekly PDF"), R("action_report_monthly", "pdf", "Monthly PDF"), R("actionable_weekly", "xlsx", "Weekly Excel"), R("actionable_monthly", "xlsx", "Monthly Excel")] },
    { key: "impact", icon: "trend", title: "Impact report", desc: "The value delivered: money at stake, potential and achieved by outcome and use case, before and after, and the evidence behind every figure. Choose the period inside the workbook.",
      items: [R("impact_report", "xlsx", "Excel workbook")] },
  ];
  const known = new Set(FAM.flatMap((x) => x.items.map((i) => `download/${i.id}.${i.ext}`)));
  const others = (files ?? []).filter((f) => !known.has(f.path) && !/\.json$/i.test(f.path)).slice().reverse();
  const ready = FAM.flatMap((x) => x.items).filter((i) => i.ok).length, total = FAM.flatMap((x) => x.items).length;
  return (
    <section className="fx-page">
      <div className="fx-rhead"><div><h2>Reports</h2><p className="sub">Built on the PC at every daily run, from the same figures as the dashboard; downloaded from there when you ask.</p></div>
        {files && <span className="fx-chip" style={{ "--mc": "var(--ok)" } as React.CSSProperties}>{ready} of {total} ready</span>}</div>
      {msg && <p className="err">{msg}</p>}
      {!files && !msg && <p className="sub">Asking the PC…</p>}
      {files && <div className="fx-rg">{FAM.map((x) => (
        <div key={x.key} className="panel fx-rc">
          <div className="fx-rh"><span className="fx-ri"><Icon name={x.icon} /></span><div><h2>{x.title}</h2><span className="sub">{x.items.filter((i) => i.ok).length} of {x.items.length} ready</span></div></div>
          <p>{x.desc}</p>
          <div className="fx-rl">{x.items.map((i) => (
            <div key={i.id} className={i.ok ? "" : "off"}>
              <span className="fx-rx">{i.ext.toUpperCase()}</span>
              <span className="fx-rn"><b>{i.label}</b><span className="sub">{i.note}{i.f ? ` · ${Math.ceil(i.f.bytes / 1024)} KB` : ""}</span></span>
              <button className="btn sm" disabled={!i.ok || busy === `download/${i.id}.${i.ext}`} onClick={() => void get(`download/${i.id}.${i.ext}`)}>
                <Icon name="download" />{busy === `download/${i.id}.${i.ext}` ? "Fetching…" : "Download"}</button></div>))}</div>
        </div>))}</div>}
      {files && others.length > 0 && <details className="panel fx-na"><summary><b>Earlier and other report files</b> <span className="sub">{others.length} file{others.length === 1 ? "" : "s"} kept on the PC</span></summary>
        <div className="tbl" style={{ marginTop: 10 }}><table className="fx-t"><thead><tr><th>File</th><th>Made</th><th className="n">Size</th><th /></tr></thead><tbody>
          {others.map((f) => <tr key={f.path}><td>{f.path.split("/").pop()}<span className="sub mono">{f.path}</span></td><td className="sub">{fmtD(f.modified)}</td>
            <td className="n sub">{Math.ceil(f.bytes / 1024)} KB</td><td className="n"><button className="btn sm" disabled={busy === f.path} onClick={() => void get(f.path)}><Icon name="download" />Download</button></td></tr>)}</tbody></table></div></details>}
      {files && !files.length && <div className="empty">No reports yet. They are made after the next daily run.</div>}
    </section>
  );
}


export function TeamEditor({ companyId, isOwner, team, basis, booksAsOf, hasAgent, onSaved }: {
  companyId: string; isOwner: boolean; team?: TeamRole[]; basis?: string; booksAsOf: string; hasAgent: boolean; onSaved: () => void }) {
  const [rows, setRows] = useState<TeamRole[]>(team ?? []);
  const isFixed = (b?: string) => !!b && /^\d{4}-\d{2}-\d{2}$/.test(b);
  const [rd, setRd] = useState(isFixed(basis) ? "fixed" : basis || "sync_date");
  const [fixed, setFixed] = useState(isFixed(basis) ? basis! : "");
  useEffect(() => { setRd(isFixed(basis) ? "fixed" : basis || "sync_date"); setFixed(isFixed(basis) ? basis! : ""); }, [basis]);
  const [msg, setMsg] = useState("");
  const [pending, start] = useTransition();
  useEffect(() => { if (team) setRows(team); }, [team]);
  if (!hasAgent) return null;
  return (
    <div className="panel">
      <h2>Reporting date</h2>
      <p className="hint">Every overdue day, ageing bucket, DSO and bill table for this company - on the screens, in the messages and in the reports -
        is measured at this one date. Today&apos;s date is used only for timing: when a reminder is due and promised dates.
        {booksAsOf && <> Currently: <b>{fmtD(booksAsOf, false)}</b>.</>}</p>
      <div className="row" style={{ justifyContent: "flex-start", gap: 8, marginBottom: 18 }}>
        <select aria-label="Reporting date" value={rd} disabled={!isOwner} onChange={(e) => setRd(e.target.value)} style={{ width: "auto" }}>
          <option value="sync_date">The date Tally was last read (recommended)</option>
          <option value="latest_voucher">The date of the last voucher in Tally (books not kept up to date)</option>
          <option value="today">Today</option>
          <option value="fixed">A fixed date (a closed period)</option>
        </select>
        {rd === "fixed" && <input type="date" aria-label="Fixed reporting date" value={fixed} disabled={!isOwner} onChange={(e) => setFixed(e.target.value)} style={{ width: "auto" }} />}
      </div>
      <h2>Your team</h2>
      <p className="hint">Internal actions (dispatch holds, credit alerts, corrections for the accounts team), the copies on reminders and every
        escalation go to these people. They are kept on this company&apos;s PC. A role left blank shows as &quot;no email on file&quot; and its message cannot be sent.</p>
      {!team && <p className="sub">Reading from the PC…</p>}
      {team && <div className="tbl"><table><thead><tr><th>Role</th><th>Name</th><th>Email</th></tr></thead><tbody>
        {rows.map((r, i) => <tr key={r.role}><td><b>{r.label}</b></td>
          <td><input aria-label={`${r.label} name`} value={r.name} disabled={!isOwner} onChange={(e) => setRows(rows.map((x, j) => j === i ? { ...x, name: e.target.value } : x))} /></td>
          <td><input aria-label={`${r.label} email`} type="email" value={r.email} disabled={!isOwner} onChange={(e) => setRows(rows.map((x, j) => j === i ? { ...x, email: e.target.value } : x))} /></td></tr>)}
      </tbody></table></div>}
      {isOwner && team && <div className="btns"><button className="btn pri" disabled={pending} onClick={() => start(async () => {
        if (rd === "fixed" && !/^\d{4}-\d{2}-\d{2}$/.test(fixed)) return setMsg("Choose the fixed reporting date.");
        const r = await saveTeam(companyId, rows.map(({ role, name, email }) => ({ role, name, email })), rd === "fixed" ? fixed : rd);
        if (!r.ok) return setMsg(r.error);
        setMsg(r.data.recheck === "not_started" ? "Saved." : "Saved. FlowIQ is re-checking so drafts use the new addresses."); onSaved();
      })}>{pending ? "Saving…" : "Save"}</button>{msg && <span className={/^Saved/.test(msg) ? "ok" : "err"}>{msg}</span>}</div>}
    </div>
  );
}
