"use client";
/* Finance Overview: where the money stands, in the order a CFO reads it.
   1. the green band: revenue for the year to date, a one-line verdict and the six figures that matter most;
   2. what needs attention (ranked signals, each opens the figure behind it);
   3. revenue to profit and funding (from the Tally group tree, gen_financials.py), when the ledgers are available;
   4. cash: billed vs collected, money in vs money out, liquidity;
   5. working capital and receivables health;
   6. what needs your approval and the impact this month; the daily position; what the data cannot show.
   Every figure comes from outcomes/overview.json (positions.py, one calculation for the whole product) and the daily figures.
   Every KPI opens its formula, source and the rows behind it. A figure that cannot be worked out says why. */
import { useMemo, useState } from "react";
import { N, fmtD, money, type Action, type Figures, type Workspace } from "./model";
import { ActionRow, hubStage, live } from "./Hub";
import { ImpactStrip, days } from "./Impact";
import { Bar, FX, InOut, KpiTile, Lines, MetricDrawer, MiniTable, MonthBars, PosNeg, Readout, Signals, TipBox, avail, fmtK, monLabel, signed, useTip,
  type Kpi, type Signal } from "./fx";

const AGE_C = ["#11804F", "#C9A227", "#D9731A", "#DA6A3A", "#C94A33", "#9E2F22"];
const ageName = (b: string) => (/not due/i.test(b) ? "Not yet due" : /credit days/i.test(b) ? b : `${b} days`);
const ageColor = (b: string, i: number) => (/credit days/i.test(b) ? "#A7ADA9" : AGE_C[i] ?? AGE_C[5]!);
const nn = (v: unknown) => (v == null || v === "" || !Number.isFinite(Number(v)) ? null : Number(v));
const pct = (a: number | null, b: number | null) => (a == null || !b ? null : a / b * 100);

type Model = ReturnType<typeof build>;
function build(fg: Figures) {
  const p = fg.position ?? {}, rc = fg.receivables, py = fg.payables, M = fg.monthly ?? [];
  const FL = fg.financials && !fg.financials.error && fg.financials.pl ? fg.financials : undefined, Q = FL?.pl, BS = FL?.bs;
  const asOn = fg.reporting_date || p.as_on || "";
  const from = FL?.checks?.from || (M[0] ? M[0].period + "-01" : "");
  const span = from && asOn ? Math.max(1, Math.round((Date.parse(asOn) - Date.parse(from)) / 864e5) + 1) : null;
  const sum = (k: "billed" | "collected" | "bought" | "paid") => M.reduce((t, m) => t + N(m[k]), 0);
  const billed = sum("billed"), collected = sum("collected"), bought = sum("bought"), paid = sum("paid");
  const full = M.slice(0, -1).slice(-3), avgPaid = full.length ? full.reduce((t, m) => t + N(m.paid), 0) / full.length : null;
  const revenue = Q ? Q.revenue : nn(p.revenue), cash = nn(p.cash_bank), dso = nn(p.dso), dpo = nn(p.dpo), dio = nn(p.dio);
  const NOLED = "Needs the Tally ledger groups, which arrive with the next run";
  const K: Record<string, Kpi> = {};
  const add = (key: string, label: string, value: number | null, fmt: Kpi["fmt"], formula: string, src: string, why = "Not in the Tally data FlowIQ reads") => { K[key] = { key, label, value, fmt, formula, src, why }; };
  add("revenue", "Revenue, year to date", revenue, "m", Q ? "Sales accounts and direct incomes, movement in the year (before GST)" : "Sales ledgers, movement in the period", Q ? "Tally ledgers, grouped by Tally's own group tree" : "Trial balance from Tally");
  add("run_rate", "Yearly pace", revenue != null && span ? revenue / span * 365 : null, "m", "Revenue ÷ days in the period × 365", "Revenue and the reporting date");
  add("direct", "Purchases and direct costs", Q ? Q.direct_costs : null, "m", "Purchase accounts + direct expenses, movement in the year", "Tally ledgers", NOLED);
  add("gross_profit", "Gross profit", Q ? Q.gross_profit_before_stock : null, "m", "Revenue − purchases − direct expenses, before the closing-stock adjustment", "Tally ledgers", NOLED);
  add("gross_margin", "Gross margin", Q ? pct(Q.gross_profit_before_stock, Q.revenue) : null, "p", "Gross profit ÷ revenue, before the closing-stock adjustment", "Tally ledgers", NOLED);
  add("ebitda", "EBITDA", Q ? Q.ebitda : null, "m", "Gross profit + other income − operating expenses (indirect expenses other than depreciation and interest)", "Tally ledgers; depreciation and interest picked out by ledger name", NOLED);
  add("ebitda_margin", "EBITDA margin", Q ? pct(Q.ebitda, Q.revenue) : null, "p", "EBITDA ÷ revenue", "Tally ledgers", NOLED);
  add("opex", "Operating expenses", Q ? Q.operating_expenses : null, "m", "Indirect expenses other than depreciation and interest", "Tally ledgers", NOLED);
  add("opex_ratio", "Overheads to revenue", Q ? pct(Q.operating_expenses, Q.revenue) : null, "p", "Operating expenses ÷ revenue", "Tally ledgers", NOLED);
  add("depreciation", "Depreciation", Q ? Q.depreciation : null, "m", "Indirect expense ledgers named depreciation or amortisation", "Tally ledgers", NOLED);
  add("interest", "Interest and finance costs", Q ? Q.interest : null, "m", "Indirect expense ledgers named interest or finance cost", "Tally ledgers", NOLED);
  add("pbt", "Profit before tax", Q ? Q.pbt_before_stock : null, "m", "EBITDA − depreciation − interest, before the closing-stock adjustment and tax", "Tally ledgers", NOLED);
  add("interest_cover", "Interest cover", Q && Q.interest > 0 ? Q.ebit / Q.interest : null, "x", "(EBITDA − depreciation) ÷ interest", "Tally ledgers", Q ? "No interest cost in the year" : NOLED);
  add("loans", "Borrowings", BS ? BS.loans_total : null, "m", "Closing balance of the Loans (Liability) group: secured, unsecured and bank overdraft", "Tally ledgers", NOLED);
  add("loans_change", "Change in borrowings", BS ? BS.loans_total - BS.loans_total_open : null, "m", "Borrowings now − borrowings at the start of the year", "Tally ledgers", NOLED);
  add("net_debt", BS && BS.loans_total - BS.cash_bank < 0 ? "Net cash" : "Net debt", BS ? BS.loans_total - BS.cash_bank : null, "m", "Borrowings − cash and bank (negative means more cash than debt)", "Tally ledgers", NOLED);
  add("debt_ebitda", "Borrowings to EBITDA", BS && Q && Q.ebitda > 0 && span ? BS.loans_total / (Q.ebitda / span * 365) : null, "x", "Borrowings ÷ EBITDA at its yearly pace", "Tally ledgers", Q ? "EBITDA is not positive" : NOLED);
  add("cash", "Cash and bank", cash, "m", "Cash-in-hand + bank accounts, net of bank overdraft", "Trial balance from Tally");
  add("cash_cover", "Cash cover", cash != null && avgPaid ? cash / avgPaid : null, "mo", "Cash and bank ÷ average monthly payments to suppliers (last three complete months)", "Trial balance and payment vouchers", avgPaid ? "Not in the Tally data FlowIQ reads" : "Needs three months of supplier payments");
  add("collection", "Collected against billing", billed ? collected / billed * 100 : null, "p", "Receipts from customers ÷ customer billing, over the months shown", "Customer vouchers in Tally (loans, capital and own transfers left out)", "No customer billing in the period");
  add("trade_cash", "Net trade cash", M.length ? collected - paid : null, "m", "Receipts from customers − payments to suppliers, over the months shown", "Customer and supplier vouchers in Tally");
  add("wc", "Working capital", nn(p.working_capital), "m", "Current assets − current liabilities, from the trial balance", "Trial balance from Tally");
  add("receivables", "Receivables", nn(p.receivables), "m", "Closing balance of Sundry Debtors", "Trial balance from Tally");
  add("payables", "Payables", nn(p.payables), "m", "Closing balance of Sundry Creditors", "Trial balance from Tally");
  add("dso", "Days sales outstanding", dso, "d", "Receivables ÷ a year of customer billing × 365", "Trial balance and customer vouchers", "Needs customer billing in Tally");
  add("dpo", "Days payables outstanding", dpo, "d", "Payables ÷ a year of supplier billing × 365", "Trial balance and supplier vouchers", "Needs supplier billing in Tally");
  add("dio", "Days inventory", dio, "d", "Inventory ÷ cost of goods × 365", "Trial balance from Tally", "No stock ledgers in Tally");
  add("ccc", "Cash cycle", dso != null && dpo != null ? dso + (dio ?? 0) - dpo : null, "d", `Days sales outstanding${dio != null ? " + days inventory" : ""} − days payables outstanding`, "The three figures above", "Needs both DSO and DPO");
  add("trade_liq", "Trade liquidity", (() => { const a = N(p.receivables) + N(p.advances_to_vendors) + N(cash), l = N(p.payables) + N(p.advances_from_customers); return l > 0 ? a / l : null; })(), "x",
    "(Receivables + advances to suppliers + cash) ÷ (payables + advances from customers)", "Trial balance from Tally", "No trade liabilities");
  add("overdue", "Overdue from customers", rc ? N(rc.overdue) : null, "m", "Open customer bills past their due date, after On Account credit is set against the oldest bills", "Bill-wise details in Tally", "No bill-wise customer bills in Tally");
  add("overdue_share", "Share of bills overdue", rc && rc.billwise_open ? N(rc.overdue) / rc.billwise_open * 100 : null, "p", "Overdue ÷ open customer bills", "Bill-wise details in Tally", "No bill-wise customer bills in Tally");
  add("over60", "Overdue more than 60 days", rc ? N(rc.over_60) : null, "m", "Customer bills more than 60 days past due", "Bill-wise details in Tally", "No bill-wise customer bills in Tally");
  add("no_terms", "Bills with no credit days", rc ? N(rc.no_terms) : null, "m", "Open customer bills that have no due date in Tally (FlowIQ never assumes terms)", "Bill-wise details in Tally");
  const top1 = rc?.top_overdue?.[0];
  add("concentration", "Largest customer's share of overdue", rc && N(rc.overdue) && top1 ? N(top1.overdue) / N(rc.overdue) * 100 : null, "p", "Overdue from the largest overdue customer ÷ all overdue", "Bill-wise details in Tally", "No overdue customers");
  add("pay_overdue", "Supplier bills overdue", py ? N(py.overdue) : null, "m", "Open supplier bills past their due date", "Bill-wise details in Tally", "No bill-wise supplier bills in Tally");
  add("pay_over90", "Supplier bills over 90 days", py ? N(py.over_90) : null, "m", "Supplier bills more than 90 days past due", "Bill-wise details in Tally", "No bill-wise supplier bills in Tally");

  /* signals, ranked: risk first, then watch, then strengths */
  const S: Signal[] = [], v = (k: string) => K[k]!.value;
  if (v("ebitda") != null && v("ebitda")! < 0) S.push({ lvl: "risk", t: `Operating at a loss: EBITDA ${fmtK("m", v("ebitda"))}`, d: `Operating expenses of ${money(v("opex"))} are more than the gross profit of ${money(v("gross_profit"))}.`, k: "ebitda" });
  else if (v("pbt") != null && v("pbt")! < 0) S.push({ lvl: "risk", t: `Pre-tax loss of ${money(-v("pbt")!)}`, d: `EBITDA is ${money(v("ebitda"))}, but depreciation of ${money(v("depreciation"))} and interest of ${money(v("interest"))} take it below zero (before the closing-stock adjustment).`, k: "pbt" });
  else if (v("ebitda_margin") != null && v("ebitda_margin")! >= 15) S.push({ lvl: "good", t: `EBITDA margin of ${fmtK("p", v("ebitda_margin"))}`, d: `${money(v("ebitda"))} of EBITDA; ${money(v("pbt"))} before tax and stock adjustment.`, k: "ebitda_margin" });
  if (v("interest_cover") != null && v("interest_cover")! < 3) S.push({ lvl: "risk", t: `Interest cover is only ${fmtK("x", v("interest_cover"))}`, d: `Operating profit after depreciation covers the interest of ${money(v("interest"))} less than three times.`, k: "interest_cover" });
  if (BS && v("loans_change") != null && v("loans_change")! > 0 && v("loans_change")! >= 0.1 * Math.max(1, BS.loans_total_open)) S.push({ lvl: "watch", t: `Borrowings rose by ${money(v("loans_change"))} this year`, d: `From ${money(BS.loans_total_open)} to ${money(BS.loans_total)}.`, k: "loans_change" });
  else if (v("loans_change") != null && v("loans_change")! < -1) S.push({ lvl: "good", t: `Borrowings down by ${money(-v("loans_change")!)} this year`, d: `Now ${money(v("loans"))}.`, k: "loans_change" });
  if (cash != null && cash < 0) S.push({ lvl: "risk", t: "Bank overdraft is larger than cash", d: `Cash and bank stand at ${fmtK("m", cash)} net.`, k: "cash" });
  else if (v("cash_cover") != null && v("cash_cover")! < 1) S.push({ lvl: "risk", t: `Cash covers ${fmtK("mo", v("cash_cover"))} of supplier payments`, d: `${money(cash)} in cash and bank against about ${money(avgPaid)} paid out to suppliers a month.`, k: "cash_cover" });
  if (v("overdue_share") != null && v("overdue_share")! > 35) S.push({ lvl: "risk", t: `${fmtK("p", v("overdue_share"))} of customer bills are overdue`, d: `${money(v("overdue"))} is past due; ${money(v("over60"))} of it by more than 60 days.`, k: "overdue" });
  else if (v("over60") && v("receivables") && v("over60")! / v("receivables")! > 0.05) S.push({ lvl: "watch", t: "Customer bills ageing past 60 days", d: `${money(v("over60"))} is more than 60 days overdue.`, k: "over60" });
  if (v("concentration") != null && v("concentration")! >= 25 && top1) S.push({ lvl: "watch", t: `${top1.party} holds ${fmtK("p", v("concentration"))} of all overdue`, d: `${money(top1.overdue)} overdue from one customer.`, k: "concentration" });
  if (v("ccc") != null && v("ccc")! > 30) S.push({ lvl: "watch", t: `Customers are funded ${Math.round(v("ccc")!)} days longer than suppliers fund you`, d: `DSO ${fmtK("d", dso)} against DPO ${fmtK("d", dpo)}.`, k: "ccc" });
  else if (v("ccc") != null && v("ccc")! < 0) S.push({ lvl: "good", t: "Suppliers fund the trading cycle", d: `DPO ${fmtK("d", dpo)} is longer than DSO ${fmtK("d", dso)}.`, k: "ccc" });
  if (N(v("no_terms")) > 0) S.push({ lvl: "watch", t: `${money(v("no_terms"))} of customer bills have no credit days`, d: "They are not aged or chased. Add the credit period in Tally, or fallback credit days in Settings > Rules.", k: "no_terms" });
  if (N(v("pay_over90")) > 0) S.push({ lvl: "watch", t: "Supplier bills more than 90 days overdue", d: `${money(v("pay_over90"))}. Check MSME 45-day exposure and supplier goodwill.`, k: "pay_over90" });
  if (FL?.checks && Math.abs(N(FL.checks.opening_difference)) >= 1) S.push({ lvl: "watch", t: "Opening balances in Tally do not tally", d: `They differ by ${money(Math.abs(N(FL.checks.opening_difference)))}, usually opening stock or brought-forward profit not entered.`, k: "pbt" });
  if (v("collection") != null && v("collection")! >= 95) S.push({ lvl: "good", t: `${fmtK("p", v("collection"))} of billing collected`, d: `${money(collected)} received against ${money(billed)} billed.`, k: "collection" });
  const rank = { risk: 0, watch: 1, good: 2 } as const;
  S.sort((a, b) => rank[a.lvl] - rank[b.lvl]);
  const NA = Object.values(K).filter((k) => !avail(k));
  return { p, rc, py, M, FL, Q, BS, K, S, NA, asOn, from, span, billed, collected, bought, paid, avgPaid };
}

/* the rows behind each figure, shown in its detail panel */
function Behind({ k, m, D }: { k: string; m: Model; D: ReturnType<typeof days> }) {
  const p = m.p, Q = m.Q, BS = m.BS;
  const MON = ["revenue", "run_rate", "collection", "trade_cash", "cash_cover"];
  const PL = ["direct", "gross_profit", "gross_margin", "ebitda", "ebitda_margin", "opex", "opex_ratio", "depreciation", "interest", "pbt", "interest_cover"];
  const FU = ["loans", "loans_change", "net_debt", "debt_ebitda"];
  const AGE = ["overdue", "overdue_share", "over60", "concentration", "no_terms", "receivables"];
  const POS = ["wc", "cash", "payables", "trade_liq", "dso", "dpo", "dio", "ccc", "pay_overdue", "pay_over90"];
  return (<>
    {MON.includes(k) && <MiniTable head={["Month", "Billed", "Collected", "Bought", "Paid"]} bold={[m.M.length]}
      rows={m.M.map((r) => [monLabel(r.period), money(r.billed), money(r.collected), money(r.bought), money(r.paid)]).concat([["Total", money(m.billed), money(m.collected), money(m.bought), money(m.paid)]])} />}
    {Q && (PL.includes(k) || k === "revenue") && <>
      <MiniTable head={["Revenue to profit", "Year to date", "% of revenue"]} bold={[0, 3, 6, 9]} rows={([["Revenue", Q.revenue], ["Purchases", -Q.purchases], ["Direct expenses", -Q.direct_expenses], ["Gross profit", Q.gross_profit_before_stock],
        ["Other income", Q.other_income], ["Operating expenses", -Q.operating_expenses], ["EBITDA", Q.ebitda], ["Depreciation", -Q.depreciation], ["Interest", -Q.interest], ["Profit before tax", Q.pbt_before_stock]] as [string, number][])
        .map(([l, v]) => [l, fmtK("m", v), Q.revenue ? `${(Math.abs(v) / Q.revenue * 100).toFixed(1)}%` : "—"])} />
      <MiniTable head={["Month", "Revenue", "Gross profit", "Operating exp.", "EBITDA", "Pre-tax"]} rows={(m.FL?.monthly ?? []).map((r) => [monLabel(r.period), money(r.revenue), money(r.gross_profit_before_stock), money(r.operating_expenses), fmtK("m", r.ebitda), fmtK("m", r.pbt_before_stock)])} />
      {PL.includes(k) && <MiniTable head={["Expense ledger", "Group", "Year to date"]} rows={(m.FL?.expenses ?? []).filter((x) => x.amount > 0).map((x) => [x.ledger, x.group, money(x.amount)])} />}</>}
    {BS && FU.includes(k) && <MiniTable head={["Funding", "Start of year", "Now"]} rows={[["Borrowings (all)", money(BS.loans_total_open), money(BS.loans_total)], ["Secured loans", "—", money(BS.secured_loans)],
      ["Bank overdraft / cash credit", "—", money(BS.bank_od)], ["Unsecured loans", "—", money(BS.unsecured_loans)], ["Cash and bank", fmtK("m", BS.cash_bank_open), fmtK("m", BS.cash_bank)],
      ["Fixed assets (net)", money(BS.fixed_assets_net_open), money(BS.fixed_assets_net)]]} />}
    {AGE.includes(k) && m.rc && <>
      <MiniTable head={["Age", "Amount", "Share"]} rows={m.rc.buckets.map((b) => [ageName(b.bucket), money(b.amount), m.rc!.billwise_open ? `${(N(b.amount) / m.rc!.billwise_open * 100).toFixed(1)}%` : "—"])} />
      <MiniTable head={["Customer", "Overdue", "Ledger balance", "Oldest"]} rows={m.rc.top_overdue.map((t) => [t.party, money(t.overdue), money(t.ledger_balance), `${t.oldest_days} days`])} /></>}
    {POS.includes(k) && <MiniTable head={["Position", "Balance"]} rows={([["Cash and bank", p.cash_bank], ["Receivables", p.receivables], ["Advances to suppliers", p.advances_to_vendors], ["GST input credit", p.gst_input_balance],
      ["Inventory", p.inventory], ["Payables", p.payables], ["Advances from customers", p.advances_from_customers], ["Duties and taxes (net)", p.duties_taxes_net], ["Working capital", p.working_capital]] as [string, number | undefined][])
      .filter(([, v]) => v != null).map(([l, v]) => [l, fmtK("m", N(v))])} />}
    {["dso", "dpo", "cash", "overdue", "receivables", "wc"].includes(k) && D.length > 0 && <MiniTable head={["Day", "Receivables", "Overdue", "Cash and bank", "DSO"]}
      rows={D.slice(-30).reverse().map((x) => [fmtD(x.date, false), money(x.position?.receivables), money(x.receivables?.overdue), fmtK("m", N(x.position?.cash_bank)), x.position?.dso != null ? `${Math.round(N(x.position.dso))} days` : "—"])} />}
    {p.basis && <p className="hint">{p.basis}</p>}
  </>);
}

export function OverviewView({ ws, ucName, open, go, company }: { ws: Workspace; ucName: (u: string) => string; open: (id: string) => void; go: (section: string, seg?: string) => void; company?: string }) {
  const [side, setSide] = useState<"sales" | "buy">("sales");
  const [det, setDet] = useState<string | null>(null);
  const { tip, on } = useTip();
  const fg = ws.figures;
  const m = useMemo(() => (fg ? build(fg) : null), [fg]);
  const D = days(ws);
  const A: Action[] = live(ws.actions);
  if (!fg || !m) return <div className="empty">The figures appear after the next run: the agent reads Tally and works out the position, receivables, payables and cash once a day.</div>;
  const K = m.K, rc = m.rc, p = m.p;
  const todo = A.filter((a) => hubStage(a) === "approve").sort((a, b) => Number(!!b.check) - Number(!!a.check) || N(b.amount_at_stake) - N(a.amount_at_stake));
  const verdict = [avail(K.revenue) && avail(K.run_rate) ? <>Revenue of <b>{money(K.revenue!.value)}</b>{m.span ? ` in ${m.span} days` : ""}, running at <b>{money(K.run_rate!.value)}</b> a year</> : null,
    avail(K.gross_margin) ? <>a <b>{fmtK("p", K.gross_margin!.value)}</b> gross margin</> : null,
    avail(K.ebitda) ? <>EBITDA of <b>{fmtK("m", K.ebitda!.value)}</b>{avail(K.pbt) ? (K.pbt!.value! < 0 ? <> and a <b>pre-tax loss of {money(-K.pbt!.value!)}</b></> : <> and <b>{money(K.pbt!.value)}</b> before tax</>) : null}</> : null,
    avail(K.cash_cover) ? <>cash covers <b>{fmtK("mo", K.cash_cover!.value)}</b> of supplier payments</> : avail(K.cash) ? <>cash and bank of <b>{fmtK("m", K.cash!.value)}</b></> : null].filter(Boolean);
  const flags = m.S.filter((s) => s.lvl !== "good").length;
  const ag = [...(rc?.buckets ?? []), ...(N(rc?.no_terms) > 0 ? [{ bucket: "No credit days in Tally", amount: N(rc?.no_terms) }] : [])];
  const agT = ag.reduce((t, x) => t + N(x.amount), 0) || 1, bw = N(rc?.billwise_open), dd = bw - N(p.receivables);
  const tops = rc?.top_overdue ?? [], tmx = Math.max(1, ...tops.map((t) => N(t.overdue)));
  const comp: [string, number, 1 | -1][] = ([["Cash and bank", p.cash_bank, 1], ["Receivables", p.receivables, 1], ["Advances to suppliers", p.advances_to_vendors, 1], ["GST input credit", p.gst_input_balance, 1],
    ["Inventory", p.inventory, 1], ["Payables", p.payables, -1], ["Advances from customers", p.advances_from_customers, -1]] as [string, number | undefined, 1 | -1][])
    .filter(([, v]) => N(v) !== 0).map(([l, v, s]) => [l, N(v), s]);
  const listed = comp.reduce((t, [, v, s]) => t + v * s, 0), other = avail(K.wc) ? K.wc!.value! - listed : null;
  const cmx = Math.max(1, ...comp.map(([, v]) => Math.abs(v)), Math.abs(other ?? 0));
  const exps = (m.FL?.expenses ?? []).filter((x) => x.amount > 0).slice(0, 8), emx = Math.max(1, ...exps.map((x) => x.amount));
  const bridge: [string, number, boolean][] = m.Q ? ([["Revenue", m.Q.revenue, true], ["Purchases and direct costs", -m.Q.direct_costs, false], ["Gross profit", m.Q.gross_profit_before_stock, true],
    ["Other income", m.Q.other_income, false], ["Operating expenses", -m.Q.operating_expenses, false], ["EBITDA", m.Q.ebitda, true], ["Depreciation", -m.Q.depreciation, false],
    ["Interest", -m.Q.interest, false], ["Profit before tax", m.Q.pbt_before_stock, true]] as [string, number, boolean][]).filter(([, v, t]) => t || Math.abs(v) >= 1) : [];
  const bmx = Math.max(1, ...bridge.map(([, v]) => Math.abs(v)));
  const dpts = D.map((x) => ({ date: x.date, rcv: nn(x.position?.receivables), od: nn(x.receivables?.overdue), cash: nn(x.position?.cash_bank), dso: nn(x.position?.dso) }));
  const rows = (fg.monthly ?? []).slice(-12) as unknown as { period: string; [k: string]: number | string }[];
  const onK = (k: string) => setDet(k);
  const dk = det ? K[det] : undefined;
  return (
    <section className="fx-page">
      <section className="hero fx-hero" aria-label="Financial position">
        <div className="fx-hl">
          <div className="hx-k"><span className="live"><i />From Tally</span>
            {m.from && <span>{fmtD(m.from, false)} – {fmtD(m.asOn, false)}</span>}
            {ws.sync?.books_as_of && <span>books up to {fmtD(ws.sync.books_as_of, false)}</span>}</div>
          <button className="hx-big fx-b" onClick={() => onK("revenue")}>
            <span className="v">{avail(K.revenue) ? money(K.revenue!.value) : "—"}</span><span className="t">revenue, year to date</span></button>
          {verdict.length > 0 && <p className="fx-verdict">{verdict.map((x, i) => <span key={i}>{i ? (i === verdict.length - 1 ? "; " : ", ") : ""}{x}</span>)}.
            {flags > 0 && <span className="fx-flag">{flags} point{flags === 1 ? "" : "s"} need{flags === 1 ? "s" : ""} attention</span>}</p>}
          <div className="fx-act">
            <button className="btn sm fx-onG" onClick={() => go("settings:reports")}>Reports</button>
            <button className="btn sm fx-onG" onClick={() => go("impact")}>Business impact</button></div>
        </div>
        <div className="fx-hr">
          <Readout k={avail(K.gross_margin) ? K.gross_margin : K.receivables} onOpen={onK} sub={avail(K.gross_margin) ? `${money(K.gross_profit?.value)} gross profit` : "ledger balance"} />
          <Readout k={K.cash} onOpen={onK} sub={avail(K.cash_cover) ? `${fmtK("mo", K.cash_cover!.value)} of supplier payments` : "closing balance"} spark={dpts.map((x) => x.cash).filter((x): x is number => x != null).slice(-30)} />
          <Readout k={K.wc} onOpen={onK} sub={avail(K.ccc) ? `cash cycle ${fmtK("d", K.ccc!.value)}` : "current assets less current liabilities"} />
          <Readout k={K.overdue} onOpen={onK} sub={avail(K.overdue_share) ? `${fmtK("p", K.overdue_share!.value)} of open customer bills` : ""} spark={dpts.map((x) => x.od).filter((x): x is number => x != null).slice(-30)} />
          <Readout k={K.dso} onOpen={onK} sub={avail(K.dpo) ? `suppliers give ${fmtK("d", K.dpo!.value)}` : ""} spark={dpts.map((x) => x.dso).filter((x): x is number => x != null).slice(-30)} />
          {avail(K.ebitda) ? <Readout k={K.ebitda} onOpen={onK} good={K.ebitda!.value! > 0} sub={`${avail(K.ebitda_margin) ? fmtK("p", K.ebitda_margin!.value) + " margin · " : ""}${avail(K.pbt) ? (K.pbt!.value! < 0 ? "pre-tax loss " + money(-K.pbt!.value!) : "pre-tax " + money(K.pbt!.value)) : ""}`} />
            : <Readout k={K.collection} onOpen={onK} sub={`${money(m.collected)} received`} />}
        </div>
      </section>

      <Signals list={m.S} onOpen={onK} />

      {m.Q && <>
        <div className="fx-2">
          <div className="panel"><div className="fx-h"><h2>From revenue to profit</h2><span className="sub">Year to date, from the Tally ledgers · before the closing-stock adjustment and tax</span></div>
            <div className="fx-wc">{bridge.map(([l, v, t]) => <div key={l} className={`fx-wr ${t ? "t2" : ""}`} {...on(l, [["Amount", fmtK("m", v)], ["Share of revenue", m.Q!.revenue ? `${(Math.abs(v) / m.Q!.revenue * 100).toFixed(1)}%` : "—"]])}>
              <span>{l}</span><Bar v={Math.abs(v)} mx={bmx} col={v < 0 ? (t ? "var(--crit)" : FX.out) : t ? FX.a : FX.in} /><b className={`num ${v < 0 && t ? "neg" : ""}`}>{fmtK("m", v)}</b></div>)}</div></div>
          <div className="panel fx-stack"><h2>Profitability and funding</h2>
            <KpiTile k={K.ebitda_margin} onOpen={onK} sub={avail(K.opex_ratio) ? `${fmtK("p", K.opex_ratio!.value)} of revenue spent on overheads` : ""} />
            <KpiTile k={K.interest_cover} onOpen={onK} sub={avail(K.interest) ? `${money(K.interest!.value)} interest` : ""} />
            <KpiTile k={K.loans} onOpen={onK} sub={avail(K.loans_change) && Math.abs(K.loans_change!.value!) >= 1 ? `${K.loans_change!.value! > 0 ? "up" : "down"} ${money(Math.abs(K.loans_change!.value!))} this year` : "unchanged this year"} />
            <KpiTile k={K.net_debt} onOpen={onK} sub={avail(K.debt_ebitda) ? `borrowings ${fmtK("x", K.debt_ebitda!.value)} yearly EBITDA` : K.net_debt?.label === "Net cash" ? "cash exceeds borrowings" : ""} /></div>
        </div>
        <div className="fx-2">
          <div className="panel"><div className="fx-h"><h2>EBITDA by month</h2><span className="sub">Bars: EBITDA · dot: profit before tax · before stock movement</span></div>
            <PosNeg rows={(m.FL?.monthly ?? []) as unknown as { period: string; [k: string]: number | string }[]} k="ebitda" label="EBITDA" dotK="pbt_before_stock" dotL="Profit before tax"
              extra={(r) => [["Revenue", money(r.revenue)], ["Operating expenses", money(r.operating_expenses)], ["Depreciation", money(r.depreciation)], ["Interest", money(r.interest)]]} />
            <div className="fx-leg"><span><i style={{ background: FX.in }} />EBITDA</span><span><i style={{ background: FX.out }} />Negative EBITDA</span><span><i style={{ background: FX.c, borderRadius: "50%" }} />Profit before tax</span></div></div>
          <div className="panel"><div className="fx-h"><h2>Where the money goes</h2><button className="linkbtn" onClick={() => onK("opex")}>All expenses →</button></div>
            <div className="fx-top">{exps.map((x) => <div key={x.ledger} {...on(x.ledger, [["Amount", money(x.amount)], ["Group", x.group], ["Share of revenue", m.Q!.revenue ? `${(x.amount / m.Q!.revenue * 100).toFixed(1)}%` : "—"]])}>
              <span>{x.ledger}</span><Bar v={x.amount} mx={emx} col={x.class === "direct_exp" ? FX.b : x.class === "opex" ? FX.c : FX.mut} /><b className="num">{money(x.amount)}</b></div>)}
              {!exps.length && <div className="sub">No expense ledgers in the period.</div>}</div>
            <div className="fx-leg"><span><i style={{ background: FX.b }} />Direct</span><span><i style={{ background: FX.c }} />Operating</span><span><i style={{ background: FX.mut }} />Depreciation and interest</span></div></div>
        </div>
      </>}

      <div className="fx-2">
        <div className="panel"><div className="fx-h"><h2>{side === "sales" ? "Billed and collected" : "Bought and paid"}</h2><span className="sub">Each month, from Tally</span>
          <div className="segtabs"><button className="seg" aria-pressed={side === "sales"} onClick={() => setSide("sales")}>Customers</button><button className="seg" aria-pressed={side === "buy"} onClick={() => setSide("buy")}>Suppliers</button></div></div>
          {side === "sales" ? <MonthBars rows={rows} a={["billed", "Billed", FX.a]} b={["collected", "Collected", FX.b]} /> : <MonthBars rows={rows} a={["bought", "Bought", FX.a]} b={["paid", "Paid", FX.b]} />}
          <div className="fx-leg"><span><i style={{ background: FX.a }} />{side === "sales" ? "Billed" : "Bought"}</span><span><i style={{ background: FX.b }} />{side === "sales" ? "Collected" : "Paid"}</span>
            <span>Only customer and supplier entries: loans, capital and transfers between your own accounts are left out.</span></div></div>
        <div className="panel fx-stack"><h2>Revenue and margin</h2>
          <KpiTile k={K.revenue} onOpen={onK} sub={avail(K.run_rate) ? `${money(K.run_rate!.value)} a year at this pace` : ""} />
          <KpiTile k={K.gross_profit} onOpen={onK} sub={avail(K.direct) ? `after ${money(K.direct!.value)} purchases and direct costs` : ""} />
          <KpiTile k={K.collection} onOpen={onK} sub={`${money(m.collected)} received of ${money(m.billed)} billed`} />
          <KpiTile k={K.trade_cash} onOpen={onK} tone={N(K.trade_cash?.value) < 0 ? "neg" : "pos"} sub="customers in, less suppliers out" /></div>
      </div>

      <div className="fx-2">
        <div className="panel"><div className="fx-h"><h2>Cash in and cash out</h2><span className="sub">Collected from customers above the line, paid to suppliers below · ring = net for the month</span></div>
          <InOut rows={rows} inK="collected" outK="paid" inL="Collected from customers" outL="Paid to suppliers" />
          <div className="fx-leg"><span><i style={{ background: FX.in }} />Collected</span><span><i style={{ background: FX.out }} />Paid</span>
            <span>Over the months shown: <b className={N(K.trade_cash?.value) < 0 ? "neg" : "pos"}>{signed(N(K.trade_cash?.value))}</b></span></div></div>
        <div className="panel fx-stack"><h2>Liquidity</h2>
          <KpiTile k={K.cash} onOpen={onK} tone={N(K.cash?.value) < 0 ? "neg" : undefined} sub={N(p.cash_bank) < 0 ? "net overdrawn: bank overdraft above cash" : "closing balance"} />
          <KpiTile k={K.cash_cover} onOpen={onK} sub="at the average monthly supplier payments" />
          <KpiTile k={K.trade_liq} onOpen={onK} sub="trade assets over trade liabilities" />
          <KpiTile k={K.payables} onOpen={onK} sub={avail(K.pay_overdue) ? `${money(K.pay_overdue!.value)} overdue to suppliers` : "ledger balance"} /></div>
      </div>

      <div className="fx-2 even">
        <div className="panel"><div className="fx-h"><h2>Working capital</h2><button className="linkbtn" onClick={() => onK("wc")}>{fmtK("m", K.wc?.value)} →</button></div>
          <div className="fx-wc">{comp.map(([l, v, s]) => <div key={l} className="fx-wr" {...on(l, [[s > 0 ? "Adds" : "Uses", money(v)]])}><span>{l}</span><Bar v={Math.abs(v)} mx={cmx} col={s > 0 ? FX.in : FX.out} /><b className="num">{s < 0 ? "−" : ""}{money(v)}</b></div>)}
            {other != null && Math.abs(other) >= 1 && <div className="fx-wr o" {...on("Statutory and other items", [["Net effect", signed(other)], ["What it is", "duties, taxes and other current balances"]])}><span>Statutory and other items (net)</span><Bar v={Math.abs(other)} mx={cmx} col={FX.mut} /><b className="num">{fmtK("m", other)}</b></div>}
            {avail(K.wc) && <div className="fx-wr t"><span>Working capital</span><span /><b className="num">{fmtK("m", K.wc!.value)}</b></div>}</div>
          <div className="fx-cyc">{([["dso", "Customers take"], ["dio", "Stock is held"], ["dpo", "Suppliers give"], ["ccc", "Net cycle"]] as const).map(([k, l]) =>
            <button key={k} className={`fx-b ${avail(K[k]) ? "" : "na"}`} onClick={() => onK(k)}><span>{l}</span><b>{avail(K[k]) ? fmtK("d", K[k]!.value) : "n/a"}</b></button>)}</div></div>
        <div className="panel"><div className="fx-h"><h2>Receivables health</h2><button className="linkbtn" onClick={() => onK("overdue")}>{avail(K.overdue) ? `${money(K.overdue!.value)} overdue` : ""} →</button></div>
          {ag.length ? <>
            <div className="fx-age" role="img" aria-label="Customer bills by age">{ag.map((x, i) => N(x.amount) > 0 ? <i key={x.bucket} style={{ width: `${(N(x.amount) / agT * 100).toFixed(2)}%`, background: ageColor(x.bucket, i) }}
              {...on(ageName(x.bucket), [["Amount", money(x.amount), ageColor(x.bucket, i)], ["Share", `${(N(x.amount) / agT * 100).toFixed(1)}%`]])} /> : null)}</div>
            <div className="fx-leg">{ag.map((x, i) => N(x.amount) > 0 ? <span key={x.bucket}><i style={{ background: ageColor(x.bucket, i) }} />{ageName(x.bucket)} {money(x.amount)}</span> : null)}</div>
            {Math.abs(dd) >= 1 && <p className="hint">Receivables in the ledger are {money(p.receivables)}; the {money(Math.abs(dd))} difference is {dd > 0 ? "customer bills shown at full value whose party has credit not yet matched to a bill" : "balances not tracked bill by bill, or receipts and credits not yet matched to bills"}.</p>}
          </> : <div className="empty">No bill-wise customer data in Tally.</div>}
          {tops.length > 0 && <><h3 style={{ marginTop: 14 }}>Largest overdue customers</h3>
            <div className="fx-top">{tops.slice(0, 6).map((t) => <div key={t.party} {...on(t.party, [["Overdue", money(t.overdue), "var(--crit)"], ["Ledger balance", money(t.ledger_balance)], ["Oldest bill", `${t.oldest_days} days`]])}>
              <span>{t.party}</span><Bar v={N(t.overdue)} mx={tmx} col="var(--crit)" /><b className="num">{money(t.overdue)}</b></div>)}</div></>}
          <div className="fx-mini"><KpiTile k={K.over60} onOpen={onK} sub="" /><KpiTile k={K.pay_overdue} onOpen={onK} sub={avail(K.pay_over90) && N(K.pay_over90!.value) ? `${money(K.pay_over90!.value)} over 90 days` : "supplier bills past due"} /></div></div>
      </div>

      <div className="fx-2">
        <div className="panel"><div className="fx-h"><h2>Needs your approval</h2><span className="sub">Highest priority first; &quot;Check first&quot; items lead</span>
          {todo.length > 4 && <button className="linkbtn" onClick={() => go("hub", "approve")}>See all {todo.length} →</button>}</div>
          {todo.length ? <div className="alist">{todo.slice(0, 4).map((a) => <ActionRow key={a.finding_id} a={a} ucName={ucName} onOpen={() => open(a.finding_id)} />)}</div>
            : <div className="empty">Nothing waiting for you. New items appear here after the next sync.</div>}</div>
        <div className="panel"><div className="fx-h"><h2>Impact this month</h2><button className="linkbtn" onClick={() => go("impact")}>Business impact →</button></div>
          <ImpactStrip ws={ws} /></div>
      </div>

      <div className="panel"><div className="fx-h"><h2>Daily position</h2><span className="sub">End-of-day figures from Tally{D.length ? ` · ${fmtD(D[0]!.date, false)} to ${fmtD(D[D.length - 1]!.date, false)}` : ""}</span></div>
        <Lines pts={dpts} label="Daily position" series={[["rcv", "Receivables", FX.a], ["od", "Overdue from customers", "var(--crit)"], ["cash", "Cash and bank", FX.c]]} /></div>

      {m.NA.length > 0 && <details className="panel fx-na"><summary><b>What this data cannot show yet</b> <span className="sub">{m.NA.length} figure{m.NA.length === 1 ? "" : "s"}, listed so a blank is never read as zero</span></summary>
        <div className="fx-nal">{m.NA.map((k) => <div key={k.key}><b>{k.label}</b><span>{k.why}</span></div>)}</div></details>}

      <TipBox tip={tip} />
      {dk && <MetricDrawer k={dk} company={company ?? ""} onClose={() => setDet(null)}><Behind k={dk.key} m={m} D={D} /></MetricDrawer>}
    </section>
  );
}
