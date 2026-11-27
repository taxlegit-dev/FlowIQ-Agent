"use client";
/* Shared pieces of the CFO reporting screens (Finance Overview, Business Impact, Reports).
   One visual language: a deep-green band with the headline figure, ranked signal cards, panels that pair a chart with the
   KPIs behind it, and a detail panel for every KPI (its value, how it is calculated, where it comes from, the rows behind it).
   A figure that cannot be worked out is shown as "Not available" with the reason, never as zero.
   Charts use one money axis each (no dual axes); every mark has a hover card. */
import { useEffect, useRef, useState, type ReactNode } from "react";
import { N, fmtD, lakh, money } from "./model";

/* chart colours (validated: lightness band, chroma floor, colour-blind separation, contrast on white) */
export const FX = { a: "#00806A", b: "#A8790B", c: "#3B5FC0", in: "#178548", out: "#D6402B", mut: "#919C97" } as const;

export type Fmt = "m" | "p" | "d" | "mo" | "x" | "n";
export type Kpi = { key: string; label: string; value: number | null; fmt: Fmt; formula: string; src: string; why?: string };
export const avail = (k?: Kpi) => !!k && k.value != null && Number.isFinite(k.value);
export function fmtK(fmt: Fmt, v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "Not available";
  if (fmt === "m") return (v < 0 ? "−" : "") + money(Math.abs(v));
  if (fmt === "p") return `${v.toFixed(1)}%`;
  if (fmt === "d") return `${Math.round(v)} days`;
  if (fmt === "mo") return `${v.toFixed(1)} months`;
  if (fmt === "x") return `${v.toFixed(1)}×`;
  return String(Math.round(v));
}
export const signed = (v: number) => (v < 0 ? "−" : "+") + money(Math.abs(v));

/* ---------------------------------------------------------------- hover card */
export type TipRow = [string, string, string?];
export type TipState = { x: number; y: number; t: string; rows: TipRow[] } | null;
export function useTip() {
  const [tip, setTip] = useState<TipState>(null);
  const on = (t: string, rows: TipRow[]) => ({
    onMouseMove: (e: React.MouseEvent) => setTip({ x: e.clientX, y: e.clientY, t, rows }),
    onMouseLeave: () => setTip(null),
  });
  return { tip, on };
}
export function TipBox({ tip }: { tip: TipState }) {
  if (!tip) return null;
  const left = Math.min(tip.x + 14, (typeof window !== "undefined" ? window.innerWidth : 1200) - 260);
  return (
    <div className="fx-tip" style={{ left, top: tip.y + 14 }} role="tooltip">
      <b>{tip.t}</b>
      {tip.rows.map(([l, v, c], i) => <div key={i}><span>{c && <i style={{ background: c }} />}{l}</span><em>{v}</em></div>)}
    </div>
  );
}

/* ---------------------------------------------------------------- small marks */
export function Bar({ v, mx, col }: { v: number; mx: number; col?: string }) {
  const w = Math.max(v > 0 ? 1.5 : 0, Math.min(100, (v || 0) / (mx || 1) * 100));
  return <span className="fx-bar"><i style={{ width: `${w.toFixed(1)}%`, ...(col ? { background: col } : {}) }} /></span>;
}
export function Spark({ vals }: { vals: number[] }) {
  const v = vals.filter((x) => Number.isFinite(x));
  if (v.length < 2) return null;
  const mx = Math.max(...v), mn = Math.min(...v), r = (mx - mn) || 1;
  const d = v.map((x, i) => `${i ? "L" : "M"}${(i / (v.length - 1) * 100).toFixed(2)},${(23 - (x - mn) / r * 20).toFixed(2)}`).join("");
  return <svg className="spark" viewBox="0 0 100 26" preserveAspectRatio="none" aria-hidden="true"><path className="a" d={`${d}L100,26L0,26Z`} /><path className="l" d={d} vectorEffect="non-scaling-stroke" /></svg>;
}

/* a KPI tile; clicking it opens the detail panel */
export function KpiTile({ k, sub, onOpen, tone }: { k?: Kpi; sub?: string; onOpen: (key: string) => void; tone?: "neg" | "pos" }) {
  if (!k) return null;
  const ok = avail(k);
  return (
    <button className={`fx-kpi fx-b ${ok ? "" : "na"}`} onClick={() => onOpen(k.key)} aria-label={`${k.label}: open the detail`}>
      <span className="l">{k.label}</span>
      <span className={`v ${tone ?? ""}`}>{fmtK(k.fmt, k.value)}</span>
      <span className="s">{ok ? sub ?? "" : k.why}</span>
    </button>
  );
}
/* a readout on the green band */
export function Readout({ k, sub, onOpen, spark, good }: { k?: Kpi; sub?: string; onOpen: (key: string) => void; spark?: number[]; good?: boolean }) {
  if (!k) return null;
  const ok = avail(k);
  return (
    <button className={`hx-r ${good ? "good" : ""}`} onClick={() => onOpen(k.key)}>
      <span className="l">{k.label}</span><span className="v">{fmtK(k.fmt, k.value)}</span>
      <span className="s">{ok ? sub ?? "" : k.why}</span>{spark && <Spark vals={spark} />}
    </button>
  );
}

/* ---------------------------------------------------------------- signals */
export type Signal = { lvl: "risk" | "watch" | "good"; t: string; d: string; k: string };
const LVL = { risk: ["Needs attention", "var(--crit)"], watch: ["Watch", "var(--med)"], good: ["Strength", "var(--ok)"] } as const;
export function Signals({ list, onOpen, max = 6 }: { list: Signal[]; onOpen: (key: string) => void; max?: number }) {
  if (!list.length) return null;
  return (
    <section className="fx-sig" aria-label="What needs attention">
      {list.slice(0, max).map((s, i) => (
        <button key={i} className={`fx-s fx-b ${s.lvl}`} onClick={() => onOpen(s.k)}>
          <span className="k" style={{ color: LVL[s.lvl][1] }}>{LVL[s.lvl][0]}</span><b>{s.t}</b><span>{s.d}</span>
        </button>))}
    </section>
  );
}

/* ---------------------------------------------------------------- metric detail panel */
export function MetricDrawer({ k, company, onClose, children }: { k: Kpi; company: string; onClose: () => void; children?: ReactNode }) {
  useEffect(() => { const f = (e: KeyboardEvent) => e.key === "Escape" && onClose(); window.addEventListener("keydown", f); return () => window.removeEventListener("keydown", f); }, [onClose]);
  return (<>
    <div className="scrim" onClick={onClose} />
    <aside className="drawer fx-dw" role="dialog" aria-label={k.label}>
      <div className="cf-top" style={{ padding: "18px 24px" }}>
        <button className="cf-x" onClick={onClose} aria-label="Close">×</button>
        <span className="sub">{company}</span><h2 style={{ fontSize: 20, marginTop: 4 }}>{k.label}</h2>
        <div className="fx-dv">{fmtK(k.fmt, k.value)}</div>
      </div>
      <div className="fx-dbody">
        <div className="fx-def">
          <div><span>How it is calculated</span><b>{k.formula}</b></div>
          <div><span>Source</span><b>{k.src}</b></div>
          {!avail(k) && k.why && <div><span>Why it is not shown</span><b>{k.why}</b></div>}
        </div>
        {children}
      </div>
    </aside>
  </>);
}
export function MiniTable({ head, rows, bold }: { head: string[]; rows: (string | number)[][]; bold?: number[] }) {
  if (!rows.length) return null;
  return (
    <div className="tbl"><table className="fx-t"><thead><tr>{head.map((h, i) => <th key={i} className={i ? "n" : ""}>{h}</th>)}</tr></thead>
      <tbody>{rows.map((r, i) => <tr key={i} style={bold?.includes(i) ? { fontWeight: 600 } : undefined}>{r.map((c, j) => <td key={j} className={j ? "n" : ""}>{c}</td>)}</tr>)}</tbody></table></div>
  );
}

/* ---------------------------------------------------------------- charts */
function useWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null); const [w, setW] = useState(0);
  useEffect(() => { const el = ref.current; if (!el) return; const ro = new ResizeObserver(() => setW(el.clientWidth)); ro.observe(el); setW(el.clientWidth); return () => ro.disconnect(); }, []);
  return [ref, w] as const;
}
const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export const monLabel = (p: string) => `${MON[Number(p.slice(5, 7)) - 1] ?? p}${p.slice(0, 4) !== String(new Date().getFullYear()) ? " " + p.slice(2, 4) : ""}`;
function niceTop(mx: number) { const s = Math.pow(10, Math.floor(Math.log10(Math.max(1, mx)))); return Math.ceil(mx / s) * s; }

/** Two series per month as side-by-side bars (e.g. billed vs collected), one money axis. */
export function MonthBars({ rows, a, b, h = 250 }: { rows: { period: string; [k: string]: number | string }[]; a: [string, string, string]; b: [string, string, string]; h?: number }) {
  const [ref, W] = useWidth<HTMLDivElement>(); const { tip, on } = useTip();
  if (!rows.length) return <div className="empty">No monthly figures in Tally yet.</div>;
  const L = 52, R = 10, T = 12, B = 28, top = niceTop(Math.max(1, ...rows.flatMap((m) => [N(m[a[0]]), N(m[b[0]])])));
  const n = rows.length, bw = W ? (W - L - R) / n : 0, y = (v: number) => T + (h - T - B) * (1 - v / top), w = Math.max(3, Math.min(22, bw * 0.32));
  return (
    <div ref={ref} style={{ position: "relative" }}>
      {W > 0 && <svg className="fx-svg" width={W} height={h} role="img" aria-label={`${a[1]} and ${b[1]} by month`}>
        {[0, .25, .5, .75, 1].map((f) => <g key={f}><line className="fx-grid" x1={L} x2={W - R} y1={y(top * f)} y2={y(top * f)} /><text className="fx-tk" x={L - 8} y={y(top * f) + 4} textAnchor="end">{lakh(top * f)}</text></g>)}
        {rows.map((m, i) => { const cx = L + bw * i + bw / 2, va = N(m[a[0]]), vb = N(m[b[0]]);
          return <g key={m.period} {...on(monLabel(String(m.period)), [[a[1], money(va), a[2]], [b[1], money(vb), b[2]], [va >= vb ? `${a[1]}, not yet ${b[1].toLowerCase()}` : `${b[1]} beyond ${a[1].toLowerCase()}`, money(Math.abs(va - vb))]])}>
            <rect x={L + bw * i} y={T} width={bw} height={h - T - B} fill="transparent" />
            <rect x={cx - w - 1} y={y(va)} width={w} height={Math.max(0, h - B - y(va))} rx={3} fill={a[2]} />
            <rect x={cx + 1} y={y(vb)} width={w} height={Math.max(0, h - B - y(vb))} rx={3} fill={b[2]} />
            {(W > 520 || i % 2 === 0 || i === n - 1) && <text className="fx-tk" x={cx} y={h - 9} textAnchor="middle">{monLabel(String(m.period))}</text>}</g>; })}
      </svg>}
      <TipBox tip={tip} />
    </div>
  );
}

/** Money in above the line, money out below, net for the month as a ring. */
export function InOut({ rows, inK, outK, inL, outL, h = 250 }: { rows: { period: string; [k: string]: number | string }[]; inK: string; outK: string; inL: string; outL: string; h?: number }) {
  const [ref, W] = useWidth<HTMLDivElement>(); const { tip, on } = useTip();
  if (!rows.length) return <div className="empty">No monthly figures in Tally yet.</div>;
  const L = 52, R = 10, T = 10, B = 26, mx = niceTop(Math.max(1, ...rows.flatMap((m) => [N(m[inK]), N(m[outK])])));
  const mid = T + (h - T - B) / 2, Y = (v: number) => mid - v / mx * (h - T - B) / 2, n = rows.length, bw = W ? (W - L - R) / n : 0, w = Math.max(4, Math.min(30, bw * 0.46));
  let cum = 0;
  return (
    <div ref={ref} style={{ position: "relative" }}>
      {W > 0 && <svg className="fx-svg" width={W} height={h} role="img" aria-label={`${inL} and ${outL} by month`}>
        {[mx / 2, 0, -mx / 2].map((v) => <g key={v}><line className="fx-grid" x1={L} x2={W - R} y1={Y(v)} y2={Y(v)} style={v === 0 ? { stroke: "var(--mut)", opacity: .5 } : undefined} />
          <text className="fx-tk" x={L - 8} y={Y(v) + 4} textAnchor="end">{v ? (v < 0 ? "−" : "") + lakh(Math.abs(v)) : "0"}</text></g>)}
        {rows.map((m, i) => { const cx = L + bw * i + bw / 2, r = N(m[inK]), p = N(m[outK]), net = r - p; cum += net;
          return <g key={m.period} {...on(monLabel(String(m.period)), [[inL, money(r), FX.in], [outL, money(p), FX.out], ["Net for the month", signed(net)], ["Running total", signed(cum)]])}>
            <rect x={L + bw * i} y={T} width={bw} height={h - T - B} fill="transparent" />
            <rect x={cx - w / 2} y={Y(r)} width={w} height={Math.max(0, mid - Y(r) - 1)} rx={3} fill={FX.in} />
            <rect x={cx - w / 2} y={mid + 1} width={w} height={Math.max(0, Y(-p) - mid - 1)} rx={3} fill={FX.out} />
            <circle cx={cx} cy={Y(net)} r={5} fill="var(--panel)" stroke={net < 0 ? "var(--crit)" : "var(--ok)"} strokeWidth={2.4} />
            {(W > 520 || i % 2 === 0 || i === n - 1) && <text className="fx-tk" x={cx} y={h - 8} textAnchor="middle">{monLabel(String(m.period))}</text>}</g>; })}
      </svg>}
      <TipBox tip={tip} />
    </div>
  );
}

/** Monthly bars that can go below zero (e.g. EBITDA), with a second figure on the same money axis shown as a dot. */
export function PosNeg({ rows, k, label, dotK, dotL, extra, h = 230 }: { rows: { period: string; [k: string]: number | string }[]; k: string; label: string; dotK?: string; dotL?: string;
  extra?: (r: { period: string; [k: string]: number | string }) => TipRow[]; h?: number }) {
  const [ref, W] = useWidth<HTMLDivElement>(); const { tip, on } = useTip();
  if (!rows.length) return <div className="empty">No monthly profit and loss.</div>;
  const vs = rows.flatMap((m) => [N(m[k]), dotK ? N(m[dotK]) : 0]), mx = niceTop(Math.max(1, ...vs.map(Math.abs))), lo = Math.min(0, ...vs) < 0 ? -mx : 0;
  const L = 56, R = 10, T = 10, B = 26, Y = (v: number) => T + (h - T - B) * (mx - v) / (mx - lo), n = rows.length, bw = W ? (W - L - R) / n : 0, w = Math.max(4, Math.min(34, bw * 0.5));
  return (
    <div ref={ref} style={{ position: "relative" }}>
      {W > 0 && <svg className="fx-svg" width={W} height={h} role="img" aria-label={`${label} by month`}>
        {[mx, 0, ...(lo ? [lo] : [])].map((v) => <g key={v}><line className="fx-grid" x1={L} x2={W - R} y1={Y(v)} y2={Y(v)} style={v === 0 ? { stroke: "var(--mut)", opacity: .5 } : undefined} />
          <text className="fx-tk" x={L - 8} y={Y(v) + 4} textAnchor="end">{v ? (v < 0 ? "−" : "") + lakh(Math.abs(v)) : "0"}</text></g>)}
        {rows.map((m, i) => { const cx = L + bw * i + bw / 2, v = N(m[k]), y0 = Y(0), y1 = Y(v);
          return <g key={m.period} {...on(monLabel(String(m.period)), [[label, signed(v).replace("+", ""), v < 0 ? FX.out : FX.in], ...(dotK ? [[dotL ?? dotK, signed(N(m[dotK])).replace("+", ""), FX.c] as TipRow] : []), ...(extra ? extra(m) : [])])}>
            <rect x={L + bw * i} y={T} width={bw} height={h - T - B} fill="transparent" />
            <rect x={cx - w / 2} y={Math.min(y0, y1)} width={w} height={Math.max(1, Math.abs(y1 - y0))} rx={3} fill={v < 0 ? FX.out : FX.in} />
            {dotK && <circle cx={cx} cy={Y(N(m[dotK]))} r={4.5} fill={FX.c} stroke="var(--panel)" strokeWidth={2} />}
            {(W > 520 || i % 2 === 0 || i === n - 1) && <text className="fx-tk" x={cx} y={h - 8} textAnchor="middle">{monLabel(String(m.period))}</text>}</g>; })}
      </svg>}
      <TipBox tip={tip} />
    </div>
  );
}

/** Daily lines on one axis; a crosshair shows every series for the day under the pointer. */
export function Lines({ pts, series, h = 220, fmt = money, label }: { pts: { date: string; [k: string]: number | string | null }[]; series: [string, string, string][]; h?: number; fmt?: (v: number) => string; label: string }) {
  const [ref, W] = useWidth<HTMLDivElement>(); const [hi, setHi] = useState<number | null>(null); const [mp, setMp] = useState<{ x: number; y: number } | null>(null);
  const P = pts.filter((p) => series.some(([k]) => p[k] != null && Number.isFinite(Number(p[k]))));
  if (P.length < 2) return <div className="empty">The trend appears after two days of figures.</div>;
  const vals = P.flatMap((p) => series.map(([k]) => p[k]).filter((v) => v != null).map(Number));
  const lo = Math.min(0, ...vals), top = niceTop(Math.max(1, ...vals));
  const L = 56, R = 12, T = 12, B = 24, X = (i: number) => L + i * (W - L - R) / (P.length - 1), Y = (v: number) => T + (h - T - B) * (1 - (v - lo) / ((top - lo) || 1));
  const step = Math.max(1, Math.ceil(P.length / 7)), p = hi != null ? P[hi] : undefined;
  return (
    <div ref={ref} style={{ position: "relative" }}>
      {W > 0 && <svg className="fx-svg" width={W} height={h} role="img" aria-label={label}
        onMouseMove={(e) => { const r = (e.currentTarget as SVGSVGElement).getBoundingClientRect(); const i = Math.round((e.clientX - r.left - L) / ((W - L - R) / (P.length - 1))); setHi(Math.max(0, Math.min(P.length - 1, i))); setMp({ x: e.clientX, y: e.clientY }); }}
        onMouseLeave={() => { setHi(null); setMp(null); }}>
        {[0, .5, 1].map((f) => { const v = lo + (top - lo) * f; return <g key={f}><line className="fx-grid" x1={L} x2={W - R} y1={Y(v)} y2={Y(v)} /><text className="fx-tk" x={L - 8} y={Y(v) + 4} textAnchor="end">{lakh(v)}</text></g>; })}
        {series.map(([k, , col]) => <polyline key={k} fill="none" stroke={col} strokeWidth={2} strokeLinejoin="round"
          points={P.map((q, i) => (q[k] == null ? null : `${X(i).toFixed(1)},${Y(Number(q[k])).toFixed(1)}`)).filter(Boolean).join(" ")} />)}
        {hi != null && <line x1={X(hi)} x2={X(hi)} y1={T} y2={h - B} stroke="var(--mut)" strokeDasharray="3 3" />}
        {hi != null && series.map(([k, , col]) => p && p[k] != null ? <circle key={k} cx={X(hi)} cy={Y(Number(p[k]))} r={4} fill={col} stroke="var(--panel)" strokeWidth={2} /> : null)}
        {P.map((q, i) => (i % step === 0 || i === P.length - 1) ? <text key={q.date} className="fx-tk" x={X(i)} y={h - 6} textAnchor="middle">{fmtD(q.date, false).replace(/ \d{4}$/, "")}</text> : null)}
      </svg>}
      {p && mp && <TipBox tip={{ x: mp.x, y: mp.y, t: fmtD(p.date, false), rows: series.map(([k, nm, col]) => [nm, p[k] == null ? "—" : fmt(Number(p[k])), col]) }} />}
      <div className="fx-leg">{series.map(([k, nm, col]) => <span key={k}><i className="ln" style={{ background: col }} />{nm}</span>)}</div>
    </div>
  );
}
