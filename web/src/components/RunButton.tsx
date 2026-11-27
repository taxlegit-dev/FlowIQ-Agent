"use client";
import { useState, useTransition } from "react";
import { useRouter } from "next/navigation";
import { runNow } from "@/app/(app)/actions";

export function RunButton({ companyId, mode = "on_demand", label = "Run now" }: { companyId: string; mode?: "on_demand" | "profile"; label?: string }) {
  const router = useRouter();
  const [pending, start] = useTransition();
  const [msg, setMsg] = useState("");
  return (
    <span>
      <button className="ghost" disabled={pending} onClick={() => start(async () => {
        const r = await runNow(companyId, mode);
        setMsg(r.ok ? (r.data.existing ? "Already running" : "Queued") : r.error);
        if (r.ok) {
          router.refresh();
        }
      })}>{pending ? "…" : label}</button>
      {msg && <div className="mute">{msg}</div>}
    </span>
  );
}
