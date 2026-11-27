"use client";
import Image from "next/image";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { createContext, useContext, useMemo, useState } from "react";
import { logout } from "@/app/(auth)/actions";
import { Icon, type IconName } from "./Icon";

import { GROUPS } from "../company/model";

/** Company sections in the rail (the approved design): the work first, then the business areas with what is open in each,
 *  then what was read from Tally and everything that happened. Settings sit at the foot of the rail. */
export const SECTIONS: { key: string; label: string; icon: IconName; group?: string }[] = [
  { key: "hub", label: "Action Hub", icon: "inbox" },
  { key: "impact", label: "Impact report", icon: "trend" },
  { key: "overview", label: "Overview", icon: "grid" },
  ...GROUPS.map((g) => ({ key: `area:${g.key}`, label: g.label, icon: g.icon as IconName, group: "Business areas" })),
  { key: "data", label: "Data", icon: "layers", group: "-" },
  { key: "activity", label: "Activity", icon: "clock", group: "-" },
  { key: "settings", label: "Settings", icon: "gear", group: "foot" },
];

/** A business area's own checks, shown under it in the rail when the area is open ("area:rec/UC1"). */
export type SubItem = { key: string; label: string; n: number };
type Ctx = { section: string; setSection: (s: string) => void; counts: Record<string, number>; setCounts: (c: Record<string, number>) => void;
  subnav: Record<string, SubItem[]>; setSubnav: (s: Record<string, SubItem[]>) => void };
const ShellCtx = createContext<Ctx>({ section: "hub", setSection: () => undefined, counts: {}, setCounts: () => undefined, subnav: {}, setSubnav: () => undefined });
/** "area:rec/UC1" -> "area:rec" (the rail item it belongs to). */
export const baseSection = (s: string) => s.split("/")[0]!;
export const useShell = () => useContext(ShellCtx);

export function Shell({ companies, user, children }: {
  companies: { id: string; name: string }[]; user: { name: string; tenant: string; owner: boolean }; children: React.ReactNode;
}) {
  const [section, setSection] = useState("hub");
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [subnav, setSubnav] = useState<Record<string, SubItem[]>>({});
  const value = useMemo(() => ({ section, setSection, counts, setCounts, subnav, setSubnav }), [section, counts, subnav]);
  return (
    <ShellCtx.Provider value={value}>
      <div className="app">
        <Rail companies={companies} user={user} />
        <div className="stagecol"><div className="pagebody">{children}</div></div>
      </div>
    </ShellCtx.Provider>
  );
}

function Rail({ companies, user }: { companies: { id: string; name: string }[]; user: { name: string; tenant: string; owner: boolean } }) {
  const path = usePathname() || "";
  const router = useRouter();
  const { section, setSection, counts, subnav } = useShell();
  const [closed, setClosed] = useState<string>("");          // an open area the owner folded away
  const m = /^\/companies\/([0-9a-f-]{36})/.exec(path);
  const current = m ? m[1] : "";
  const groups = [...new Set(SECTIONS.map((s) => s.group ?? ""))];
  const go = (k: string) => {
    setClosed("");
    setSection(k);
    if (typeof window !== "undefined") window.history.replaceState(null, "", `${window.location.pathname}?tab=${k}`);
  };
  return (
    <aside className="rail" aria-label="Navigation">
      <Link className="mark" href="/dashboard"><Image src="/flowiq-logo.png" alt="" width={38} height={38} priority /><div><b>FlowIQ</b><small>Financial intelligence</small></div></Link>
      {companies.length > 0 && (
        <div className="cosw">
          <span className="k">Company</span>
          <select aria-label="Company" value={current} onChange={(e) => { if (e.target.value) { setSection("hub"); router.push(`/companies/${e.target.value}`); } }}>
            {!current && <option value="">Choose a company…</option>}
            {companies.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </div>
      )}
      <nav className="navl" aria-label="Sections">
        {current && groups.filter((g) => g !== "foot").map((g) => (
          <div key={g || "main"} style={{ display: "contents" }}>
            {g === "-" ? <div className="sep" /> : g && <div className="grpl">{g}</div>}
            {SECTIONS.filter((s) => (s.group ?? "") === g).map((s) => {
              const n = counts[s.key];
              const area = s.key.startsWith("area:");
              const here = baseSection(section) === s.key;
              const subs = area ? subnav[s.key] ?? [] : [];
              const open = area && here && closed !== s.key && subs.length > 0;
              return (
                <div key={s.key} className={`tabgrp ${open ? "open" : ""}`}>
                  <button className={`tab ${s.key === "hub" && n ? "hot" : ""} ${area && !n ? "zero" : ""}`} role="tab" aria-selected={here}
                    aria-expanded={area && subs.length ? open : undefined}
                    onClick={() => (here && area && subs.length ? setClosed(open ? s.key : "") : go(s.key))}>
                    <Icon name={s.icon} /><span>{s.label}</span>{n || area ? <span className="cnt">{n ?? 0}</span> : null}
                    {area && subs.length > 0 && <span className={`chev ${open ? "up" : ""}`} aria-hidden="true">›</span>}
                  </button>
                  {open && <div className="subnav" role="group" aria-label={`${s.label} checks`}>
                    <button className="subtab" aria-current={section === s.key ? "true" : undefined} onClick={() => go(s.key)}>All {s.label.toLowerCase()}<span className="cnt">{n ?? 0}</span></button>
                    {subs.map((x) => <button key={x.key} className={`subtab ${x.n ? "" : "zero"}`} aria-current={section === `${s.key}/${x.key}` ? "true" : undefined}
                      onClick={() => go(`${s.key}/${x.key}`)}>{x.label}<span className="cnt">{x.n}</span></button>)}
                  </div>}
                </div>
              );
            })}
          </div>
        ))}
        {current && <div className="sep" />}
        <Link className="tab" href="/dashboard" aria-current={path === "/dashboard" ? "page" : undefined}><Icon name="building" /><span>All companies</span></Link>
        <Link className="tab" href="/connections" aria-current={path.startsWith("/connections") ? "page" : undefined}><Icon name="plug" /><span>Connections</span></Link>
        {user.owner && <Link className="tab" href="/settings" aria-current={path.startsWith("/settings") ? "page" : undefined}><Icon name="sliders" /><span>Account settings</span></Link>}
      </nav>
      <div className="railfoot">
        {current && <button className="rlink" aria-pressed={section === "settings"} onClick={() => go("settings")}><Icon name="gear" />Settings</button>}
        <span className="who"><b>{user.name}</b><br />{user.tenant}</span>
        <form action={logout}><button type="submit">Sign out</button></form>
      </div>
    </aside>
  );
}

/** Page header used by every signed-in page (the company page has its own, with run status). */
export function PageHead({ title, sub, right }: { title: string; sub?: string; right?: React.ReactNode }) {
  return (
    <header className="topbar"><div className="in">
      <div className="crumb"><h1>{title}</h1>{sub && <span>{sub}</span>}</div>
      {right}
    </div></header>
  );
}
