"use client";
/* The Sales pipeline panel (UC67): what the CRM holds - open pipeline by stage and owner, the forecast next to the sales actually
   invoiced in Tally, and how complete the CRM data is. Read from reports/sales_pipeline.json on the client's PC. */
import { lakh, money, type SalesPipeline } from "./model";

const pct = (a: number, b: number) => (b > 0 ? Math.max(2, Math.round((100 * a) / b)) : 0);

export function SalesPanel({ sp }: { sp: SalesPipeline }) {
  const t = sp.totals, dq = sp.data_quality;
  const top = Math.max(1, ...sp.by_stage.map((s) => s.value));
  const fmax = Math.max(1, ...sp.forecast.map((f) => Math.max(f.pipeline, f.won, f.tally_sales ?? 0)));
  return (
    <section style={{ display: "grid", gap: 16 }} aria-label="Sales pipeline">
      <div className="figs">
        <div><span>Open pipeline · {t.open_deals} deals</span><b>{money(t.open_value)}</b></div>
        <div><span>Weighted by probability</span><b>{money(t.weighted_value)}</b></div>
        <div><span>Won in the last 12 months</span><b>{money(t.won_value_12m)}</b></div>
        <div><span>Win rate · average cycle</span><b>{t.win_rate_pct == null ? "—" : `${t.win_rate_pct}%`}{t.avg_cycle_days == null ? "" : ` · ${Math.round(t.avg_cycle_days)} d`}</b></div>
      </div>
      <div className="panel"><div className="fx-h"><h2>Pipeline by stage</h2><span className="sub">Open deals in Zoho CRM as of {sp.as_of}</span></div>
        {sp.by_stage.length ? <div className="tbl"><table className="fx-t"><thead><tr><th>Stage</th><th className="n">Deals</th><th className="n">Value</th><th className="n">Weighted</th><th style={{ width: "34%" }} /></tr></thead>
          <tbody>{sp.by_stage.map((s) => <tr key={s.stage}><td>{s.stage}</td><td className="n">{s.deals}</td><td className="n">{money(s.value)}</td><td className="n">{money(s.weighted)}</td>
            <td><div style={{ height: 8, borderRadius: 4, background: "var(--line)" }}><div style={{ width: `${pct(s.value, top)}%`, height: 8, borderRadius: 4, background: "#1F7A8C" }} /></div></td></tr>)}</tbody></table></div>
          : <p className="hint">No open deals.</p>}
      </div>
      <div className="panel"><div className="fx-h"><h2>Forecast and invoiced sales</h2><span className="sub">Pipeline by expected closing month, deals won, and sales booked in Tally (books to {sp.books_as_of})</span></div>
        <div className="tbl"><table className="fx-t"><thead><tr><th>Month</th><th className="n">Pipeline</th><th className="n">Weighted</th><th className="n">Won in CRM</th><th className="n">Invoiced in Tally</th><th style={{ width: "30%" }} /></tr></thead>
          <tbody>{sp.forecast.map((f) => <tr key={f.month}><td>{f.month}</td><td className="n">{lakh(f.pipeline)}</td><td className="n">{lakh(f.weighted)}</td><td className="n">{lakh(f.won)}</td>
            <td className="n">{f.tally_sales == null ? "—" : lakh(f.tally_sales)}</td>
            <td><div style={{ display: "grid", gap: 2 }}>
              <div title="Won in CRM" style={{ width: `${pct(f.won, fmax)}%`, height: 6, borderRadius: 3, background: "#1F7A8C", opacity: f.won ? 1 : 0 }} />
              <div title="Invoiced in Tally" style={{ width: `${pct(f.tally_sales ?? 0, fmax)}%`, height: 6, borderRadius: 3, background: "var(--ok)", opacity: f.tally_sales ? 1 : 0 }} />
            </div></td></tr>)}</tbody></table></div>
        <p className="sub" style={{ marginTop: 8 }}>Top bar: won in the CRM · bottom bar: invoiced in Tally to all customers.</p>
      </div>
      <div className="panel"><div className="fx-h"><h2>By deal owner</h2></div>
        <div className="tbl"><table className="fx-t"><thead><tr><th>Owner</th><th className="n">Open deals</th><th className="n">Open value</th><th className="n">Weighted</th><th className="n">Past closing date</th><th className="n">Stuck</th><th className="n">Won, 12 months</th></tr></thead>
          <tbody>{sp.by_owner.map((o) => <tr key={o.owner}><td>{o.owner}</td><td className="n">{o.open_deals}</td><td className="n">{money(o.open_value)}</td><td className="n">{money(o.weighted)}</td>
            <td className="n">{o.overdue || "—"}</td><td className="n">{o.stuck || "—"}</td><td className="n">{money(o.won_value_12m)}</td></tr>)}</tbody></table></div>
      </div>
      <div className="panel"><div className="fx-h"><h2>CRM data quality</h2><span className="sub">{dq.deals} deals read</span></div>
        <div className="figs">
          <div><span>Open deals without an amount</span><b>{dq.no_amount}</b></div>
          <div><span>Without a closing date</span><b>{dq.no_closing_date}</b></div>
          <div><span>Without an account</span><b>{dq.no_account}</b></div>
          <div><span>CRM accounts found in Tally</span><b>{dq.accounts_matched} / {dq.accounts}</b></div>
        </div>
        {(dq.converted_currency ?? 0) > 0 && <p className="sub" style={{ marginTop: 8 }}>{dq.converted_currency} deals in another currency, converted at the exchange rate on the deal.</p>}
        {dq.accounts_unmatched.length > 0 && <p className="sub" style={{ marginTop: 8 }}>Not found as a customer in Tally (by GSTIN or name): {dq.accounts_unmatched.join(", ")}</p>}
      </div>
    </section>
  );
}
