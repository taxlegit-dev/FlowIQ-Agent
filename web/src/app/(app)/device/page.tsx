import { PageHead } from "@/components/shell/Shell";
import { requireUser } from "@/lib/auth";
import { DeviceForm } from "@/components/DeviceForm";

export default async function Device({ searchParams }: { searchParams: Promise<{ code?: string }> }) {
  await requireUser("owner");
  const { code } = await searchParams;
  return (
    <div className="card" style={{ maxWidth: 520 }}>
      <PageHead title="Connect a FlowIQ Agent" sub="Pair the agent on your Tally PC with this account" />
      <p className="mute">Enter the code shown by the FlowIQ Agent on your Tally PC. Only approve a code you started yourself.</p>
      <DeviceForm initial={code ?? ""} />
    </div>
  );
}
