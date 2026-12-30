"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect } from "react";
import { Activity, FlaskConical, ListChecks, ScanLine, Shuffle } from "lucide-react";
import { cx } from "@/lib/api";

const NAV = [
  { href: "/", label: "Swap console", icon: ScanLine, key: "1" },
  { href: "/queue", label: "Queue match", icon: Shuffle, key: "2" },
  { href: "/simulation", label: "Simulation", icon: Activity, key: "3" },
  { href: "/tests", label: "Acceptance tests", icon: ListChecks, key: "4" },
];

export function Mark() {
  // A pack seen from the top: two terminals and a charge level.
  return (
    <svg width="20" height="20" viewBox="0 0 20 20" aria-hidden>
      <rect x="2.5" y="4.5" width="15" height="13" rx="3" fill="none" stroke="#ededed" strokeWidth="1.5" />
      <rect x="5.5" y="2" width="3" height="2.5" rx="0.75" fill="#ededed" />
      <rect x="11.5" y="2" width="3" height="2.5" rx="0.75" fill="#ededed" />
      <rect x="5" y="10" width="10" height="5" rx="1.25" fill="#7cc4e4" />
    </svg>
  );
}

export default function Shell({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  return (
    <div className="flex min-h-screen">
      <aside className="hidden md:flex w-[240px] shrink-0 flex-col bg-deep border-r border-line sticky top-0 h-screen">
        <div className="h-14 flex items-center gap-2 px-5">
          <Mark />
          <span className="text-[16px] font-medium tracking-[-0.01em]">IonSwap</span>
        </div>
        <div className="px-3 pt-6">
          <div className="px-2 pb-2 text-[12px] text-muted">Station</div>
          <nav className="flex flex-col gap-0.5">
            {NAV.map(({ href, label, icon: Icon, key }) => {
              const active = href === "/" ? path === "/" : path.startsWith(href);
              return (
                <Link key={href} href={href}
                  className={cx("h-9 flex items-center gap-2.5 px-2 rounded-lg transition-colors",
                    active ? "bg-raised text-fg shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]" : "text-fg2 hover:text-fg hover:bg-card")}>
                  <Icon size={16} strokeWidth={1.5} className={active ? "text-fg" : "text-muted"} />
                  <span className="flex-1">{label}</span>
                  <span className="kbd opacity-70">{key}</span>
                </Link>
              );
            })}
          </nav>
        </div>
        <div className="mt-auto px-5 py-4 border-t border-line text-[12px] leading-4 text-muted">
          <div className="flex items-center gap-2"><FlaskConical size={14} strokeWidth={1.5} /> Synthetic demo data</div>
          <div className="mt-1">HackSmart · Track 01</div>
        </div>
      </aside>
      <div className="flex-1 min-w-0">
        <div className="md:hidden h-14 flex items-center gap-2 px-4 border-b border-line">
          <Mark /><span className="font-medium">IonSwap</span>
          <nav className="ml-auto flex gap-1">
            {NAV.map(({ href, icon: Icon, label }) => (
              <Link key={href} href={href} aria-label={label} className={cx("btn btn-ghost btn-sm", path === href && "text-fg bg-raised")}>
                <Icon size={16} strokeWidth={1.5} />
              </Link>
            ))}
          </nav>
        </div>
        {children}
      </div>
      <KeyNav />
    </div>
  );
}

function KeyNav() {
  const router = useRouter();
  useEffect(() => {
    // Number keys switch pages when focus is not in a field.
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (t.closest("input,textarea,select") || e.metaKey || e.ctrlKey || e.altKey) return;
      const n = NAV.find((x) => x.key === e.key);
      if (n) router.push(n.href);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [router]);
  return null;
}
