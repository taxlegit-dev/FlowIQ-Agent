"use client";
import { useTransition } from "react";
import { revokeAgent } from "@/app/(app)/actions";

export function RevokeButton({ agentId }: { agentId: string }) {
  const [pending, start] = useTransition();
  return (
    <button className="danger" disabled={pending} onClick={() => {
      if (confirm("Disconnect this agent? It stops syncing until it is paired again.")) start(async () => { await revokeAgent(agentId); });
    }}>Disconnect</button>
  );
}
