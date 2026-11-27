"use client";
import { useState, useTransition } from "react";
import { approveDevice } from "@/app/(app)/actions";

export function DeviceForm({ initial }: { initial: string }) {
  const [code, setCode] = useState(initial);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [pending, start] = useTransition();
  return (
    <form onSubmit={(e) => { e.preventDefault(); start(async () => {
      const r = await approveDevice(code);
      setMsg(r.ok ? { ok: true, text: `Connected "${r.data.agent}". Return to the agent to connect TallyPrime.` } : { ok: false, text: r.error });
    }); }}>
      <label htmlFor="code">Code</label>
      <input id="code" value={code} onChange={(e) => setCode(e.target.value)} placeholder="ABCD-1234" autoComplete="off" />
      <button disabled={pending} style={{ marginTop: 12 }}>{pending ? "Connecting…" : "Approve this agent"}</button>
      {msg && <p className={msg.ok ? "ok" : "err"}>{msg.text}</p>}
    </form>
  );
}
