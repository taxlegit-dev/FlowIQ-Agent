"use client";
import { useActionState } from "react";
import type { FormState } from "@/app/(auth)/actions";

type Field = { name: string; label: string; type?: string; autoComplete?: string };

export function AuthForm({ action, fields, submit, next }: {
  action: (s: FormState, f: FormData) => Promise<FormState>; fields: Field[]; submit: string; next?: string;
}) {
  const [state, run, pending] = useActionState(action, undefined);
  return (
    <form action={run}>
      {fields.map((f) => (
        <div key={f.name}>
          <label htmlFor={f.name}>{f.label}</label>
          <input id={f.name} name={f.name} type={f.type ?? "text"} autoComplete={f.autoComplete} required />
        </div>
      ))}
      {next && <input type="hidden" name="next" value={next} />}
      {state?.error && <p className="err">{state.error}</p>}
      <button type="submit" disabled={pending} style={{ marginTop: 16, width: "100%" }}>{pending ? "Please wait…" : submit}</button>
    </form>
  );
}
