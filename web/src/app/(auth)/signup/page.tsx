import Link from "next/link";
import { AuthForm } from "@/components/AuthForm";
import { signup } from "../actions";

export default function Signup() {
  return (
    <div className="auth card">
      <h1>Create your FlowIQ account</h1>
      <AuthForm action={signup} submit="Create account"
        fields={[
          { name: "company", label: "Business name" }, { name: "name", label: "Your name", autoComplete: "name" },
          { name: "email", label: "Work email", type: "email", autoComplete: "email" },
          { name: "password", label: "Password (12+ characters)", type: "password", autoComplete: "new-password" },
        ]} />
      <p className="mute">Already registered? <Link href="/login">Sign in</Link></p>
    </div>
  );
}
