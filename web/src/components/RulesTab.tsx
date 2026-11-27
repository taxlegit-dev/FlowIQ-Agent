"use client";
import { useCallback, useEffect, useMemo, useRef, useState, useTransition } from "react";
import { Icon } from "./shell/Icon";
import { cached, keep } from "./company/cache";
import { exportRules, getRules, saveRules, type RuleChange, type RuleRow, type RuleSuggestion } from "@/app/(app)/actions";

type Data = { rows: RuleRow[]; suggestions: RuleSuggestion[]; sha: string; profiled_at: string | null; can_edit: boolean };
type Props = { companyId: string; hasAgent: boolean; selected: string[]; keptTitles?: string[]; version?: number | null };

const CLASS_LABEL: Record<RuleSuggestion["class"], string> = {
  proposed: "Recommended", review: "Recommended - look at the cleared items first", optional: "Optional - stricter",
  not_applicable: "Not applicable to this business",
};
const ucNum = (a: string) => (/^UC(\d+)$/.exec(a) ? Number(/^UC(\d+)$/.exec(a)![1]) : -1);
const areaOrder = (a: string) => ({ Global: 0, Severity: 1, MIS: 2, Switches: 3 } as Record<string, number>)[a] ?? 10 + ucNum(a);

/** Each company's own rules: the value in force (FlowIQ default unless changed for this company), edited here and saved to the
 *  company's rules file on its PC. Other companies keep their own values. */
export function RulesTab({ companyId, hasAgent, selected, keptTitles = [], version = null }: Props) {
  const ck = `rules:${companyId}`;
  const [d, setD] = useState<Data | null>(() => cached<Data>(ck, version) ?? null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const [edits, setEdits] = useState<Record<string, RuleChange>>({});
  const [picked, setPicked] = useState<Record<string, boolean>>({});
  const [rowErr, setRowErr] = useState<Record<string, string>>({});
  const [done, setDone] = useState<{ path: string; old: string; new: string }[]>([]);
  const [recheck, setRecheck] = useState("");
  const [scope, setScope] = useState<"selected" | "all" | "changed">("selected");
  const [q, setQ] = useState("");
  const [pending, start] = useTransition();

  const load = useCallback(async () => {
    setLoading(true); setErr("");
    const r = await getRules(companyId);
    setLoading(false);
    if (r.ok) { keep(ck, version, r.data); setD(r.data); setEdits({}); setPicked({}); setRowErr({}); } else setErr(r.error);
  }, [companyId, ck, version]);
  // read from the PC only on the first visit, or when this company changed since the copy was kept
  const dirty = useRef(false);                 // unsaved edits are never thrown away by a background change
  useEffect(() => {
    if (!hasAgent) return;
    const c = cached<Data>(ck, version);
    if (c) { setD(c); return; }
    if (dirty.current) return;
    void load();
  }, [hasAgent, ck, version, load]);

  const sel = useMemo(() => new Set(selected), [selected]);
  const rows = useMemo(() => (d?.rows ?? []).filter((r) => {
    if (scope === "changed" && !r.changed && !edits[r.path]) return false;
    if (scope === "selected" && r.use_case && !sel.has(r.use_case)) return false;
    const s = q.trim().toLowerCase();
    return !s || `${r.area} ${r.name} ${r.rule} ${r.meaning} ${r.how}`.toLowerCase().includes(s);
  }), [d, scope, sel, q, edits]);
  const areas = useMemo(() => [...new Set(rows.map((r) => r.area))].sort((a, b) => areaOrder(a) - areaOrder(b)), [rows]);
  const sugg = (d?.suggestions ?? []).filter((s) => scope !== "selected" || sel.has(s.use_case));

  if (!hasAgent) return <div className="panel"><h2>Rules</h2><p className="sub">Connect the FlowIQ agent for this company first: the rules are kept on its PC.</p></div>;

  const edit = (r: RuleRow, value: string) => setEdits((e) => {
    const n = { ...e };
    if (value === r.current) delete n[r.path]; else n[r.path] = { path: r.path, value, raw: true };
    return n;
  });
  const save = (changes: RuleChange[]) => start(async () => {
    if (!d) return;
    setErr(""); setDone([]);
    const r = await saveRules(companyId, d.sha, changes);
    if (!r.ok) return setErr(r.error);
    if (!r.data.saved) {
      setRowErr(Object.fromEntries(r.data.errors.map((x) => [x.path, x.error])));
      return setErr(r.data.errors.length ? `Nothing was saved: ${r.data.errors.length} value(s) need correcting (marked below).` : (r.data as { note?: string }).note ?? "Nothing changed.");
    }
    setDone(r.data.changes);
    setRecheck(String((r.data as { recheck?: string }).recheck ?? ""));
    await load();
  });
  const download = () => start(async () => {
    const r = await exportRules(companyId);
    if (!r.ok) return setErr(r.error);
    const bin = Uint8Array.from(atob(r.data.b64), (ch) => ch.charCodeAt(0));
    const url = URL.createObjectURL(new Blob([bin]));
    Object.assign(document.createElement("a"), { href: url, download: r.data.name }).click();
    URL.revokeObjectURL(url);
  });
  const nEdits = Object.keys(edits).length;
  dirty.current = nEdits > 0 || Object.values(picked).some(Boolean);
  const nPicked = Object.values(picked).filter(Boolean).length;

  const rowOf = (path: string) => d?.rows.find((r) => r.path === path);
  const applied = (s: RuleSuggestion) => { const r = rowOf(s.path); return !!r && r.changed && String(r.current).trim() === String(s.show).trim(); };
  const label = (s: RuleSuggestion) => s.class !== "optional" ? CLASS_LABEL[s.class]
    : s.new_items?.length ? `${CLASS_LABEL.optional} - would add ${s.new_items.length} finding(s) on this data` : `${CLASS_LABEL.optional} - no change on this data today`;
  const norm = (x: string) => x.toLowerCase().replace(/\s+/g, " ").trim();
  const keptHit = (s: RuleSuggestion) => (s.cleared_items ?? []).filter((c) => keptTitles.some((k) => norm(k).includes(norm(c)) || norm(c).includes(norm(k))));

  return (
    <section style={{ display: "grid", gap: 14 }}>
      <div className="pagehd"><div><h2>Rules for this company</h2>
        <p className="hint">These rules apply to this company only. A rule you have not changed uses the FlowIQ default; other companies keep their own.
          When you save, FlowIQ re-checks straight away on the data already on the PC.</p></div>
        <div className="btns">
          <button className="btn sm" onClick={() => void load()} disabled={loading || pending}><Icon name="refresh" />Reload</button>
          <button className="btn sm" onClick={download} disabled={!d || pending}><Icon name="download" />Download as Excel</button></div></div>
      {loading && <p className="sub">Asking the FlowIQ agent on the PC…</p>}
      {err && <div className="notice bad"><span>{err}</span></div>}
      {!!done.length && <div className="notice"><span><b>Saved {done.length} change(s).</b>{" "}
        {recheck === "after_current_run" ? "They are applied right after the run in progress." : recheck === "started" ? "FlowIQ is re-checking now - actions update in a minute or two." : "They apply from the next run."}
        <ul style={{ margin: "6px 0 0" }}>{done.map((c) => <li key={c.path}><code>{c.path}</code>: {c.old || "blank"} → {c.new || "blank"}</li>)}</ul></span></div>}
      {d && <>
        <div className="filters">
          <select value={scope} onChange={(e) => setScope(e.target.value as typeof scope)} aria-label="Which rules">
            <option value="selected">General rules + use cases switched on</option>
            <option value="all">All use cases</option>
            <option value="changed">Only rules changed for this company</option>
          </select>
          <input placeholder="Search rules" value={q} onChange={(e) => setQ(e.target.value)} />
          <span className="qsum"><b>{rows.length}</b> rules</span>
        </div>

        {!!sugg.length && <div className="panel">
          <div className="sechead"><h2>Suggestions from this company&apos;s data</h2></div>
          <p className="hint">From the company profile{d.profiled_at ? ` of ${d.profiled_at.slice(0, 10)}` : ""}: each setting was tried on this
            company&apos;s own data and the effect shows what it would change. Nothing is applied until you choose it.</p>
          <div className="tbl"><table><tbody>{sugg.map((s) => {
            const on = applied(s), hit = keptHit(s);
            return (
            <tr key={s.path}>
              <td style={{ width: 30 }}><input type="checkbox" style={{ width: "auto" }} disabled={!d.can_edit || on} checked={on || !!picked[s.path]}
                aria-label={`Apply ${s.path}`} onChange={(e) => setPicked((p) => ({ ...p, [s.path]: e.target.checked }))} /></td>
              <td><b>{s.use_case}</b> · {label(s)} {on && <span className="st closed">Applied</span>}
                <div><code>{s.path.split(".").slice(-1)[0]}</code> = {s.show}{s.was && !on ? ` (now ${s.was})` : ""}</div>
                <div className="sub">{s.why}{s.effect ? ` · ${s.effect}` : ""}</div>
                {!!s.cleared_items?.length && <div className="sub">Would clear: {s.cleared_items.join("; ")}</div>}
                {!!hit.length && <div className="warn sub"><b>Careful:</b> this would also clear {hit.length} issue(s) you or FlowIQ confirmed as real: {hit.join("; ")}</div>}
                {!!s.new_items?.length && <div className="sub">Would add: {s.new_items.join("; ")}</div>}
                {rowErr[s.path] && <div className="err">{rowErr[s.path]}</div>}</td></tr>);
          })}</tbody></table></div>
          {d.can_edit && <div className="btns"><button className="btn pri sm" disabled={!nPicked || pending}
            onClick={() => save(Object.keys(picked).filter((k) => picked[k] && !applied(sugg.find((x) => x.path === k)!)).map((path) => ({ path, raw: false })))}>
            Apply {nPicked || ""} selected suggestion(s)</button></div>}
        </div>}

        {areas.map((a) => (
          <div key={a} className="panel" style={{ padding: 0 }}>
            <div className="sechead" style={{ padding: "12px 14px 0" }}><h3>{a === "Switches" ? "Extra checks (per company)" : a}{rows.find((r) => r.area === a && r.use_case && a.startsWith("UC")) ? ` · ${rows.find((r) => r.area === a)!.name}` : ""}</h3></div>
            <div className="tbl"><table><tbody>{rows.filter((r) => r.area === a).map((r) => {
              const val = edits[r.path]?.value ?? r.current;
              return (
                <tr key={r.path} className={edits[r.path] ? "edited" : ""}>
                  <td style={{ width: "45%" }}><b>{r.meaning || r.rule}</b> <span className="sub"><code>{r.rule}</code>{r.unit ? ` · ${r.unit}` : ""}</span>
                    {r.how && <div className="sub">{r.how}</div>}
                    {r.status && <div className="warn sub">{r.status}</div>}</td>
                  <td style={{ width: "35%" }}>
                    {r.kind === "bool"
                      ? <select value={val === "yes" || val === "True" || val === "true" ? "yes" : "no"} disabled={!d.can_edit} onChange={(e) => edit(r, e.target.value)} style={{ width: "auto" }} aria-label={r.rule}>
                          <option value="yes">yes</option><option value="no">no</option></select>
                      : <input value={val} disabled={!d.can_edit} aria-label={r.rule} placeholder={r.kind === "days" ? "blank = not set" : ""} onChange={(e) => edit(r, e.target.value)} />}
                    {rowErr[r.path] && <div className="err">{rowErr[r.path]}</div>}
                  </td>
                  <td className="sub">default {r.default || "blank"}
                    {r.changed && <div><span className="st info">Changed for this company</span>{d.can_edit && <> <button className="linkbtn" onClick={() => save([{ path: r.path, reset: true }])}>reset</button></>}</div>}</td>
                </tr>);
            })}</tbody></table></div></div>))}
        {!rows.length && <div className="empty">No rules match.</div>}

        {d.can_edit && nEdits > 0 && <div className="savebar">
          <span><b>{nEdits}</b> change(s) not saved</span>
          <div className="btns">
            <button className="btn sm" onClick={() => { setEdits({}); setRowErr({}); }} disabled={pending}>Discard</button>
            <button className="btn pri sm" onClick={() => save(Object.values(edits))} disabled={pending}>{pending ? "Saving…" : "Save and re-check"}</button></div></div>}
        {!d.can_edit && <p className="sub">Only the account owner can change rules.</p>}
      </>}
    </section>
  );
}
