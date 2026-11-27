import "server-only";
import { env } from "./env";

export type SendResult = { ok: true; ref: string } | { ok: false; error: string };

const esc = (s: string) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
const textToHtml = (t: string) =>
  `<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.55;color:#1F2937;max-width:640px">${t
    .split(/\n{2,}/).map((p) => `<p>${esc(p).replace(/\n/g, "<br>")}</p>`).join("")}</div>`;

/** Brevo transactional email. The message is passed through and not stored by FlowIQ. */
export async function sendEmail(m: {
  to: string[]; cc?: string[]; subject: string; body: string; senderName?: string | null; senderEmail?: string | null; replyTo?: string | null; ref: string;
}): Promise<SendResult> {
  const e = env();
  if (!e.BREVO_API_KEY) return { ok: false, error: "Email is not configured (BREVO_API_KEY)" };
  try {
    const r = await fetch("https://api.brevo.com/v3/smtp/email", {
      method: "POST",
      headers: { "api-key": e.BREVO_API_KEY, "Content-Type": "application/json", accept: "application/json" },
      body: JSON.stringify({
        sender: { name: m.senderName || e.BREVO_DEFAULT_SENDER_NAME, email: m.senderEmail || e.BREVO_DEFAULT_SENDER_EMAIL },
        to: m.to.map((email) => ({ email })),
        ...(m.cc?.length ? { cc: m.cc.map((email) => ({ email })) } : {}),
        ...(m.replyTo ? { replyTo: { email: m.replyTo } } : {}),
        subject: m.subject,
        textContent: m.body,
        htmlContent: textToHtml(m.body),
        headers: { "X-FlowIQ-Ref": m.ref },
        tags: ["flowiq"],
      }),
      signal: AbortSignal.timeout(20_000),
    });
    const j = (await r.json().catch(() => ({}))) as { messageId?: string; message?: string };
    return r.ok ? { ok: true, ref: j.messageId ?? "" } : { ok: false, error: `Brevo ${r.status}: ${j.message ?? r.statusText}` };
  } catch {
    return { ok: false, error: "Brevo could not be reached" };
  }
}

/** SmartPing WhatsApp campaign API (same request the existing whatsapp_send.py builds). */
export async function sendWhatsApp(m: { mobile10: string; params: string[]; ref: string }): Promise<SendResult> {
  const e = env();
  if (!e.SMARTPING_API_URL || !e.SMARTPING_API_KEY || !e.SMARTPING_CAMPAIGN) return { ok: false, error: "WhatsApp is not configured (SmartPing)" };
  if (!/^[6-9]\d{9}$/.test(m.mobile10)) return { ok: false, error: "not a valid Indian mobile number" };
  try {
    const r = await fetch(e.SMARTPING_API_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        apiKey: e.SMARTPING_API_KEY, campaignName: e.SMARTPING_CAMPAIGN,
        destination: e.SMARTPING_DESTINATION_FORMAT === "10digit" ? m.mobile10 : `91${m.mobile10}`,
        userName: m.params[0] ?? "", templateParams: m.params, source: "FlowIQ",
      }),
      signal: AbortSignal.timeout(20_000),
    });
    const t = await r.text();
    const failed = !r.ok || /"success"\s*:\s*false|"status"\s*:\s*"?(error|failed)/i.test(t);
    return failed ? { ok: false, error: `SmartPing ${r.status}: ${t.slice(0, 160)}` } : { ok: true, ref: m.ref };
  } catch {
    return { ok: false, error: "SmartPing could not be reached" };
  }
}
