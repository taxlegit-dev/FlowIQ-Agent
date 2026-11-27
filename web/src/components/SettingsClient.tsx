"use client";
import { PageHead } from "./shell/Shell";
import { useState, useTransition } from "react";
import { addUser, removeUser, saveTenant } from "@/app/(app)/actions";

type Tenant = { review_min_confidence: number; review_drop_amount: number; sender_name: string | null; sender_email: string | null; reply_to: string | null; plan: string };

export function SettingsClient({ tenant, users, audit, me }: { tenant: Tenant; me: string;
  users: { id: string; email: string; name: string; role: string; last_login_at: string | null }[]; audit: { at: string; actor: string; event: string; ref: string | null }[] }) {
  const [f, setF] = useState({ review_min_confidence: tenant.review_min_confidence, review_drop_amount: tenant.review_drop_amount,
    sender_name: tenant.sender_name ?? "", sender_email: tenant.sender_email ?? "", reply_to: tenant.reply_to ?? "" });
  const [nu, setNu] = useState({ email: "", name: "", role: "checker" as "checker" | "maker" | "viewer", password: "" });
  const [msg, setMsg] = useState("");
  const [pending, start] = useTransition();
  return (
    <>
      <PageHead title="Account settings" sub="Review policy, sender details, users and activity" />
      <div className="card" style={{ maxWidth: 640 }}>
        <h2>FlowIQ Review gate</h2>
        <p className="mute">FlowIQ reviews every issue against the books before it becomes an action. If the review would clear an issue but is less sure than this level, or the amount is at or above this value, the action is kept and marked Check first, so you decide on it in the Action Hub.</p>
        <div className="row">
          <div><label>Minimum confidence to drop automatically</label><input type="number" step="0.05" min="0.5" max="0.99" value={f.review_min_confidence}
            onChange={(e) => setF({ ...f, review_min_confidence: Number(e.target.value) })} /></div>
          <div><label>Clearing at or above (₹) is marked Check first</label><input type="number" min="0" value={f.review_drop_amount}
            onChange={(e) => setF({ ...f, review_drop_amount: Number(e.target.value) })} /></div>
        </div>
        <h2 style={{ marginTop: 16 }}>Email sender (Brevo)</h2>
        <p className="mute">The sender address must be verified in Brevo. Leave blank to use FlowIQ&apos;s default sender.</p>
        <div className="row">
          <div><label>Sender name</label><input value={f.sender_name} onChange={(e) => setF({ ...f, sender_name: e.target.value })} /></div>
          <div><label>Sender email</label><input type="email" value={f.sender_email} onChange={(e) => setF({ ...f, sender_email: e.target.value })} /></div>
        </div>
        <label>Reply-to (used when FlowIQ reply capture is off)</label><input type="email" value={f.reply_to} onChange={(e) => setF({ ...f, reply_to: e.target.value })} />
        <button style={{ marginTop: 12 }} disabled={pending} onClick={() => start(async () => { const r = await saveTenant(f); setMsg(r.ok ? "Saved" : r.error); })}>Save</button>
        <p className="mute">Plan: {tenant.plan} · any number of companies · all use cases available to every company</p>
      </div>
      <div className="card">
        <h2>Users</h2>
        <p className="mute">Owner: everything. Checker: approves actions and review decisions. Maker: views and drafts. Viewer: read only.</p>
        <table><tbody>{users.map((u) => (
          <tr key={u.id}><td>{u.name}</td><td>{u.email}</td><td>{u.role}</td><td className="mute">{u.last_login_at?.slice(0, 16) ?? "never"}</td>
            <td>{u.id !== me && u.role !== "owner" && <button className="ghost" onClick={() => start(async () => { const r = await removeUser(u.id); setMsg(r.ok ? "Removed" : r.error); })}>Remove</button>}</td></tr>))}</tbody></table>
        <div className="row" style={{ marginTop: 12 }}>
          <input placeholder="Name" value={nu.name} onChange={(e) => setNu({ ...nu, name: e.target.value })} />
          <input placeholder="Email" type="email" value={nu.email} onChange={(e) => setNu({ ...nu, email: e.target.value })} />
          <select value={nu.role} onChange={(e) => setNu({ ...nu, role: e.target.value as typeof nu.role })}><option value="checker">Checker</option><option value="maker">Maker</option><option value="viewer">Viewer</option></select>
          <input placeholder="Temporary password (12+)" type="password" value={nu.password} onChange={(e) => setNu({ ...nu, password: e.target.value })} />
          <button disabled={pending} onClick={() => start(async () => { const r = await addUser(nu); setMsg(r.ok ? "User added" : r.error); })}>Add</button>
        </div>
        {msg && <p className="mute">{msg}</p>}
      </div>
      <div className="card"><h2>Audit log</h2>
        <table><tbody>{audit.map((a, i) => <tr key={i}><td className="mute">{a.at.slice(0, 19)}</td><td>{a.actor}</td><td>{a.event}</td><td className="mute">{a.ref}</td></tr>)}</tbody></table></div>
    </>
  );
}
