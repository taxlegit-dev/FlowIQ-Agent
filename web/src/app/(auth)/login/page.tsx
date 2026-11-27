import Link from "next/link";
import { AuthForm } from "@/components/AuthForm";
import { login } from "../actions";

export default async function Login({ searchParams }: { searchParams: Promise<{ next?: string }> }) {
  const { next } = await searchParams;
  return (
    <div className="auth card">
      <h1>Sign in to FlowIQ</h1>
      <AuthForm action={login} submit="Sign in" next={next}
        fields={[{ name: "email", label: "Email", type: "email", autoComplete: "email" }, { name: "password", label: "Password", type: "password", autoComplete: "current-password" }]} />
      <p className="mute">New to FlowIQ? <Link href="/signup">Create an account</Link></p>
    </div>
  );
}
