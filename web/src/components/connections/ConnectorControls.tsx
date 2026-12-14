"use client";
import { useState, useTransition } from "react";
import { dismissSuggestion, fetchConnectionsNow, switchOnConnectorChecks } from "@/app/(app)/connections/actions";

type Props = { companyId: string; provider: string; status: string | null; isOwner: boolean; canRun: boolean; checksOff: string[];
               suggested: boolean; short: string };

/** Fetch now / switch on the checks / not now - for one connector of one company. Connecting, signing in again and disconnecting
 *  happen in the FlowIQ agent on the PC, where the sign-in is kept. */
export function ConnectorControls(p: Props) {
  const [pending, start] = useTransition();
  const [msg, setMsg] = useState<string>("");
  const live = p.status === "connected" || p.status === "error";
  const run = (fn: () => Promise<{ ok: boolean; error?: string; data?: unknown }>, ok: string) =>
    start(async () => { const r = await fn(); setMsg(r.ok ? ok : (r.error ?? "Not done")); });
  return (
    <div style={{ display: "grid", gap: 6 }}>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
        {live && p.canRun && <button disabled={pending} onClick={() => run(() => fetchConnectionsNow(p.companyId), "Fetching now (with a Tally read)")}>Fetch now</button>}
        {p.isOwner && p.checksOff.length > 0 && (live || p.suggested) &&
          <button disabled={pending} onClick={() => run(() => switchOnConnectorChecks(p.companyId, p.provider), `Switched on ${p.checksOff.join(", ")}`)}>Switch on {p.checksOff.length} check{p.checksOff.length > 1 ? "s" : ""}</button>}
        {p.suggested && !live && p.canRun && <button className="ghost" disabled={pending} onClick={() => run(() => dismissSuggestion(p.companyId, p.provider), "Hidden until the reason changes")}>Not now</button>}
      </div>
      {!live && <span className="mute">{p.status === "expired" ? "Sign in again" : `Connect ${p.short}`} on the PC: FlowIQ Agent &gt; Connections.</span>}
      {msg && <span className="mute">{msg}</span>}
    </div>
  );
}
