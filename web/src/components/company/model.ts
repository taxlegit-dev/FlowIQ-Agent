/** Shapes of the company workspace (read live from the agent on the PC) and small helpers shared by the company screens. */
export type Finding = {
  finding_id: string; use_case: string; severity: string; title: string; party: string; amount_at_stake: string; expected_impact: string;
  recommended_action: string; evidence_summary: string; voucher_refs: string; root_cause_hypothesis: string; first_seen: string;
  review: "keep" | "drop" | "needs_owner" | "pending"; review_reason: string; reviewed_by: string; reviewed_at: string;
  ai_suggestion: string; confidence: number | null; owner_pending: string;
};
export type Recipient = { name: string; address: string; status: string; role: string; kind: string };
export type CommEvent = { at: string; kind: string; dir?: string; step?: number | string; tone?: string; to?: string[]; cc?: string[]; subject?: string;
  body?: string; status?: string; by?: string; text?: string; label?: string; type?: string; from?: string; channel?: string; amount?: number; promise_date?: string };
export type Draft = { stage: string; step: number | "escalation"; kind: string; tone: string; due: string; to: { name: string; address: string; role?: string }[];
  cc: { name: string; address: string; role?: string }[]; subject: string; body: string; channel: string; missing: string[]; whatsapp: boolean };
export type Comm = { group: string; group_name: string; state: string; state_label: string; next_date: string; next_action: string;
  reminders_sent: number; max_reminders: number; messages_sent: number; replied: boolean; escalated: boolean; first_sent: string; last_contact: string; bounced?: string;
  last_reply: { at: string; type: string; label: string; text: string; promise_date?: string } | null; draft: Draft | null; events: CommEvent[] };
export type TeamRole = { role: string; label: string; name: string; email: string };
export type Action = {
  finding_id: string; type: string; line: string; reason: string; subject: string; body: string; table?: { columns: string[]; rows: string[][] } | null;
  recipients: Recipient[]; cc: Recipient[]; needs_info: string; after: string; closure: string; automation: string; decision_options: string[];
  investigation: { check: string; result: string; source: string }[]; evidence: { state?: string; label?: string };
  review: { decision?: string; reason?: string; by?: string } | null; status: string; executed_at: string; delivery?: string; closed_on: string; closed_reason: string; realised: number;
  whatsapp?: { status: string } | null; tally_result?: { status: string; detail: string } | null;
  use_case: string; severity: string; party: string; title: string; amount_at_stake: string; comm?: Comm | null;
  expected_impact?: string; first_seen?: string; amount_sent?: string | number; realised_so_far?: number;
  realised_log?: { at: string; amount: number; proof?: string }[]; proof?: string; type_label?: string; sent_to?: string[];
  check?: boolean; check_reason?: string; dismissed?: boolean; current?: boolean;
};
export type Overview = {
  findings: number; use_cases: Record<string, { status?: string; reason?: string; missing?: unknown; note?: string; review?: string; findings?: number }>;
  review: { kept: number; dropped: number; needs_owner: number }; actions: Record<string, number>;
  outcomes: { identified?: number; actioned?: number; realised?: number }; inventory: Record<string, unknown>;
  profile_review: { summary: string; use_cases: { use_case: string; proposed_outcome: string; agree: boolean; concern?: string; owner_explanation: string }[] } | null;
  last_sync: string | null;
};
export type Workspace = { overview: Overview; findings: Finding[]; actions: Action[]; rule_suggestions: { finding_id: string; suggestion: string }[];
  owner_pending: { finding_id: string; decision: string; reason: string; by: string; at: string }[]; sync: { last_good_run_id?: string | null; as_of?: string | null; last_success?: string | null; books_as_of?: string | null; latest_voucher_date?: string | null };
  team?: TeamRole[]; reporting_date_basis?: string; figures?: Figures; daily?: Day[]; documents?: Documents; sales_pipeline?: SalesPipeline | null };

/** The CRM pipeline (UC67, reports/sales_pipeline.json): deals by stage and owner, forecast against Tally sales, data quality. */
export type SalesPipeline = { as_of: string; books_as_of: string; generated_at: string;
  totals: { open_deals: number; open_value: number; weighted_value: number; won_value_12m: number; lost_value_12m: number; win_rate_pct: number | null;
    avg_cycle_days: number | null; overdue_deals: number; overdue_value: number; stuck_deals: number; stuck_value: number };
  by_stage: { stage: string; deals: number; value: number; weighted: number }[];
  by_owner: { owner: string; open_deals: number; open_value: number; weighted: number; overdue: number; stuck: number; won_value_12m: number }[];
  forecast: { month: string; pipeline: number; weighted: number; won: number; tally_sales: number | null }[];
  data_quality: { deals: number; no_amount: number; no_closing_date: number; no_account: number; converted_currency?: number; accounts: number; accounts_matched: number; accounts_unmatched: string[] };
  won_not_invoiced: { party: string; amount: number; title: string }[] };

export const TYPE_LABEL: Record<string, string> = {
  dues_review: "Pooled-dues review", reminder: "Customer reminder", allocation_request: "Receipt matching task", route_dispute: "Dispute routing",
  credit_alert: "Credit-limit alert", dispatch_hold: "Dispatch-hold request", payment_hold: "Payment-hold notice",
  vendor_confirmation: "Confirmation request to the party", refund_request: "Refund / credit-note request", internal_correction: "Check and correct (internal)",
  pay_schedule: "Payment-schedule recommendation", early_payment_note: "Paid-early note (internal)", penalty_flag: "Late-payment penalty flag",
  gst_vendor_followup: "GST follow-up to supplier", gst_books_correction: "GST correction (books)", debit_note_request: "Debit-note request",
  invoice_correction: "Invoice correction task", cash_limit_review: "Cash-limit (s.40A(3)) review", late_payment_note: "Paid-late note (internal)",
  msme_dues: "MSME 45-day dues alert", credit_lapse_note: "Credit-control lapse note", grn_check: "Goods-received check",
  grn_process_note: "Receipt-note practice note", margin_review: "Under-billing review", amazon_claim: "Amazon claim", amazon_books: "Tally correction (Amazon)",
  amazon_gst: "GST correction (Amazon)",
};
export const typeLabel = (t: string) => TYPE_LABEL[t] ?? String(t || "Action").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

export const AREA: Record<string, string> = { O2C: "Receivables", P2P: "Payables & purchase", R2R: "Close & reporting", GST: "GST", "E-commerce": "Marketplace", "Housing society": "Housing society", Sales: "Sales pipeline" };
export const SEVS = ["critical", "high", "medium", "low"] as const;

export const N = (x: unknown) => { const v = Number(x); return Number.isFinite(v) ? v : 0; };
export function inr(x: unknown) {
  const v = Math.round(N(x)); const s = Math.abs(v).toString(); let o = s;
  if (s.length > 3) o = s.slice(0, -3).replace(/\B(?=(\d{2})+(?!\d))/g, ",") + "," + s.slice(-3);
  return (v < 0 ? "-" : "") + o;
}
export function money(x: unknown) {
  const v = N(x), a = Math.abs(v);
  if (a >= 1e7) return "₹" + (v / 1e7).toFixed(2) + " Cr";
  if (a >= 1e5) return "₹" + (v / 1e5).toFixed(2) + " L";
  return "₹" + inr(v);
}
const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export function fmtD(t: unknown, withTime = true) {
  const s = String(t ?? "");
  const m = /^(\d{4})-?(\d{2})-?(\d{2})(?:[T ](\d{2}):?(\d{2}))?/.exec(s);
  if (!m) return s || "—";
  const y = Number(m[1]), cur = new Date().getFullYear();
  return `${Number(m[3])} ${MON[Number(m[2]) - 1]}${y !== cur ? " " + y : ""}${withTime && m[4] ? ", " + m[4] + ":" + m[5] : ""}`;
}
export const initials = (s: string) => (String(s || "?").replace(/[^A-Za-z0-9 &]/g, " ").trim().split(/\s+/).slice(0, 2).map((w) => w[0]).join("") || "?").toUpperCase();
const PAL = ["#0F6B5B", "#2F6FDE", "#B42318", "#D9541B", "#7C3AED", "#B88700", "#1F7A4A", "#0E6B66", "#5B6660"];
export const avColor = (s: string): string => PAL[[...String(s)].reduce((h, c) => (h * 31 + c.charCodeAt(0)) >>> 0, 7) % PAL.length] ?? "#5B6660";
export const who = (f: { party?: string; title?: string }) => (f.party && f.party !== "nan" ? f.party : (String(f.title || "").split(":")[0] ?? "")).trim();

/** Where an action stands, in the words the screens use. */
export type Stage = "approve" | "followup" | "closed";
/** A follow-up step drafted from the rules is waiting for approval (it is listed with the first messages to approve). */
export const isBounced = (s?: string) => /^(bounced|blocked|marked as spam|not delivered)/i.test(s ?? "");
export const fuDue = (a: Action) => a.status !== "Closed" && a.comm?.state === "draft_ready" && !!a.comm.draft;
export const stepLabel = (s: number | string | undefined) => s === "escalation" ? "Escalation" : s === 0 || s === "0" ? "First message" : `Reminder ${s}`;
export function stageOf(a: Action): Stage {
  if (a.status === "Closed") return "closed";
  if (a.status === "Waiting for Tally confirmation" || a.status === "Approved - posting to Tally") return "followup";
  return "approve";
}
export const ACTIVE = ["queued", "running", "engine_ready", "processing", "results_ready", "storing"];
export const JOB_LABEL: Record<string, string> = {
  queued: "Waiting for the PC", running: "PC is preparing data", engine_ready: "Checking", processing: "Checking and reviewing",
  results_ready: "Sending results to the PC", storing: "Saving on the PC", done: "Done", failed: "Failed",
};

/* ---------------------------------------------------------------- business areas (the same grouping on every company) */
/** Plain names for the checks inside an area (the design's sub-categories); other checks use their catalogue name. */
export const UC_SHORT: Record<string, string> = { UC1: "Late-paying customers", UC2: "Over credit limit", UC3: "Selling to late payers", UC4: "Duplicate entries",
  UC5: "Supplier payment timing", UC6: "GST credit at risk", UC7: "Bills not matching orders", UC8: "Sales invoice errors" };
export const GROUPS: { key: string; label: string; ucs: string[]; icon: "receipt" | "wallet" | "scale" | "clipboard" | "users" | "layout" | "report" | "bar" }[] = [
  { key: "rec", label: "Receivables", ucs: ["UC1", "UC2", "UC3", "UC8"], icon: "receipt" },
  { key: "pay", label: "Payables", ucs: ["UC4", "UC5", "UC7", "UC18", "UC19", "UC20", "UC21", "UC22", "UC24"], icon: "wallet" },
  { key: "gst", label: "GST", ucs: ["UC6", "UC38"], icon: "scale" },
  { key: "proc", label: "Procurement", ucs: ["UC10", "UC11", "UC12", "UC13", "UC14", "UC15", "UC16", "UC23"], icon: "clipboard" },
  { key: "tax", label: "TDS & payroll", ucs: ["UC17", "UC39"], icon: "users" },
  { key: "inv", label: "Inventory & costing", ucs: ["UC28", "UC29", "UC30", "UC31", "UC32"], icon: "layout" },
  { key: "close", label: "Close & reporting", ucs: ["UC25", "UC26", "UC27", "UC33", "UC34", "UC36", "UC37", "UC40", "UC41", "UC42"], icon: "report" },
  { key: "mkt", label: "Marketplace", ucs: ["UC9", "UC47", "UC48", "UC49", "UC50", "UC51", "UC52", "UC54", "UC66"], icon: "bar" },
  { key: "sales", label: "Sales pipeline", ucs: ["UC67"], icon: "bar" },
  { key: "soc", label: "Housing society", ucs: ["UC55", "UC56", "UC57", "UC58", "UC59", "UC60", "UC61", "UC62", "UC63", "UC64", "UC65"], icon: "users" },
];
/** One colour per business area (avatars, the exposure map): the same on every screen. */
export const AREA_HUE: Record<string, string> = { rec: "#0F6B5B", pay: "#3B5FC0", gst: "#A0661A", proc: "#6A55A8", tax: "#B0476A", inv: "#4E7D2A", close: "#4B5563", mkt: "#C0563A", soc: "#2F6F8F", sales: "#1F7A8C", more: "#6B7280" };
export const areaHue = (uc: string) => AREA_HUE[groupOf(uc)] ?? AREA_HUE.more!;
export const daysOpen = (d?: string) => { const t = Date.parse(String(d ?? "").slice(0, 10)); return Number.isFinite(t) ? Math.max(0, Math.round((Date.now() - t) / 864e5)) : null; };
export const groupOf = (uc: string) => GROUPS.find((g) => g.ucs.includes(uc))?.key ?? "more";
export const groupLabel = (uc: string) => GROUPS.find((g) => g.ucs.includes(uc))?.label ?? "More checks";

/* ---------------------------------------------------------------- figures read from Tally (outcomes/overview.json) */
export type Ageing = { buckets: { bucket: string; amount: number }[]; overdue: number; over_60: number; over_90: number; no_terms: number;
  billwise_open: number; ledger_total: number; not_billwise: number;
  top_overdue: { party: string; overdue: number; ledger_balance: number; oldest_days: number }[] };
export type Position = { as_on?: string; revenue?: number; receivables?: number; payables?: number; advances_to_vendors?: number; advances_from_customers?: number;
  cash_bank?: number; inventory?: number; duties_taxes_net?: number; gst_input_balance?: number; dso?: number | null; dpo?: number | null; dio?: number | null;
  working_capital?: number; basis?: string };
export type Figures = { reporting_date?: string; position?: Position; receivables?: Ageing;
  payables?: { overdue: number; over_60: number; over_90: number; billwise_open: number; ledger_total: number };
  monthly?: { period: string; billed: number; collected: number; bought: number; paid: number }[];
  financials?: Financials; outcome_metric?: { use_case_metric?: Record<string, string>; realised_definition?: string } };
/** Profit and loss, funding and expenses rebuilt from the Tally group tree (gen_financials.py), year to date. */
export type Financials = { error?: string;
  pl?: { revenue: number; purchases: number; direct_expenses: number; direct_costs: number; gross_profit_before_stock: number; operating_expenses: number;
    other_income: number; ebitda: number; depreciation: number; ebit: number; interest: number; pbt_before_stock: number };
  bs?: { cash_bank: number; cash_bank_open: number; bank_od: number; secured_loans: number; unsecured_loans: number; loans_total: number; loans_total_open: number;
    fixed_assets_net: number; fixed_assets_net_open: number; capital: number; receivables: number; payables: number; stock: number | null };
  monthly?: { period: string; revenue: number; direct_costs: number; gross_profit_before_stock: number; operating_expenses: number; other_income: number;
    ebitda: number; depreciation: number; interest: number; pbt_before_stock: number }[];
  expenses?: { ledger: string; group: string; class: string; amount: number }[];
  checks?: { vouchers: number; from: string; to: string; ledgers: number; unmapped_ledgers: number; opening_difference: number; closing_difference: number; has_stock_ledgers: boolean } };
export type DayEvent = { finding_id?: string; party?: string; use_case?: string; kind: string; step?: number | string; tone?: string; label?: string; text?: string; amount?: number };
export type Day = { date: string; books_as_of?: string; position: Position; receivables: { total?: number; overdue?: number; over_60?: number; over_90?: number };
  payables: { total?: number; overdue?: number }; findings: { open: number; at_stake: number; expected: number };
  actions: { approved: number; waiting: number; closed: number; realised: number; identified: number };
  followups: { messages_sent: number; reminders_sent: number; replied: number; escalated: number; drafts_waiting: number };
  today: { events: DayEvent[]; tally: { change: string; voucher_type: string; voucher_no: string; party: string; date: string; amount: number }[] } };

/** Kinds of action whose purpose is not money (a process or a decision): never counted in money achieved or expected. */
export const NOCASH = new Set(["penalty_flag", "late_payment_note", "early_payment_note", "grn_process_note", "credit_lapse_note", "credit_alert",
  "allocation_request", "dues_review", "grn_check", "dispatch_hold"]);

export function lakh(x: unknown) {           // short Indian money for charts: 12.4 L, 3.1 Cr
  const v = N(x), a = Math.abs(v);
  return a >= 1e7 ? `${(v / 1e7).toFixed(a >= 1e8 ? 0 : 1)} Cr` : a >= 1e5 ? `${(v / 1e5).toFixed(a >= 1e6 ? 0 : 1)} L` : a >= 1e3 ? `${Math.round(v / 1e3)}k` : String(Math.round(v));
}

/* ---------------------------------------------------------------- documents from the owner's folders (agent) */
export type DocItem = { sha: string; file: string; original: string; source: string; status: "review" | "held" | "unsupported" | "ai_failed" | "accepted";
  type: string; type_name: string; confidence: number; period: string; reasons: string; rows_flagged: number; used_by: string[] };
export type Documents = { processed_at: string; totals: Record<string, number>;
  sources: { id: string; label: string; path: string; status: string; copied: number; last_copied: string; accepted?: number; review?: number; held?: number; unsupported?: number; pending?: number; processed_at?: string }[];
  items: DocItem[]; flagged_rows: { sha: string; file: string; sheet: string; row: number; problem: string }[]; types: Record<string, string>;
  overrides: Record<string, { type: string; by: string; at: string }> };
