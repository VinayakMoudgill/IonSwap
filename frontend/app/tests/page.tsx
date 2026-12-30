"use client";

import { useEffect, useState } from "react";
import { Check, ChevronDown, Play, X } from "lucide-react";
import { api, cx } from "@/lib/api";

type Cat = { id: string; group: string; title: string; expectation: string };
type Result = Cat & { passed: boolean; checks: { label: string; ok: boolean; detail: string }[];
  operator_message: string; next_action: string; error: string | null };

export default function Tests() {
  const [cat, setCat] = useState<Cat[]>([]);
  const [res, setRes] = useState<Record<string, Result>>({});
  const [running, setRunning] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => { api<Cat[]>("/api/scenarios").then(setCat).catch(() => {}); }, []);

  const runOne = async (id: string) => {
    setRunning(id);
    const r = await api<Result>(`/api/scenarios/${id}/run`, {});
    setRes((x) => ({ ...x, [id]: r }));
    return r;
  };
  const runAll = async () => {
    setRes({});
    for (const c of cat) await runOne(c.id);
    setRunning(null);
  };

  const done = Object.values(res);
  const passed = done.filter((r) => r.passed).length;
  const groups = [...new Set(cat.map((c) => c.group))];

  return (
    <main className="px-4 md:px-8 py-6 max-w-[1100px]">
      <header className="flex flex-wrap items-end gap-4">
        <div>
          <div className="text-[13px] text-muted">Exceptions at the station</div>
          <h1 className="text-[28px] leading-9 font-medium tracking-[-0.01em]">Acceptance tests</h1>
          <p className="mt-1 text-fg2 max-w-[68ch]">All 20 exceptions from the design notes, plus the worked example, boundary values and joint allocation.
            Each runs live against a fresh copy of the station, the same code pytest runs</p>
        </div>
        <div className="ml-auto flex items-center gap-4">
          {done.length > 0 && (
            <span className="text-[13px] num"><span className={passed === done.length ? "text-pos" : "text-neg"}>{passed}</span>
              <span className="text-muted"> of {cat.length} pass</span></span>
          )}
          <button className="btn btn-primary" onClick={runAll} disabled={!!running}><Play size={14} strokeWidth={1.5} /> {running ? "Running" : "Run all"}</button>
        </div>
      </header>

      {groups.map((g) => (
        <section key={g} className="mt-8">
          <h2 className="text-[13px] text-muted px-1 pb-2">{g === "Core" ? "Core behaviour" : `${g} exceptions`}</h2>
          <div className="card divide-y divide-[rgb(237_237_237/0.08)]">
            {cat.filter((c) => c.group === g).map((c) => {
              const r = res[c.id];
              const isOpen = open === c.id && r;
              return (
                <div key={c.id}>
                  <div className="flex items-center gap-4 px-5 py-3">
                    <span className="w-6 font-mono text-[12px] text-muted">{c.id}</span>
                    <div className="flex-1 min-w-0">
                      <div>{c.title}</div>
                      <div className="text-[12px] text-muted truncate">{c.expectation}</div>
                    </div>
                    {r ? (
                      <button onClick={() => setOpen(isOpen ? null : c.id)} className="inline-flex items-center gap-1.5 text-[13px]">
                        {r.passed ? <span className="text-pos inline-flex items-center gap-1.5"><Check size={14} strokeWidth={1.5} /> Pass</span>
                          : <span className="text-neg inline-flex items-center gap-1.5"><X size={14} strokeWidth={1.5} /> Fail</span>}
                        <ChevronDown size={14} strokeWidth={1.5} className={cx("text-muted transition-transform", isOpen && "rotate-180")} />
                      </button>
                    ) : running === c.id ? <span className="text-[13px] text-muted">Running</span> : (
                      <button className="btn btn-ghost btn-sm" onClick={async () => { await runOne(c.id); setRunning(null); setOpen(c.id); }}>Run</button>
                    )}
                  </div>
                  {isOpen && (
                    <div className="px-5 pb-4 pl-[60px] rise">
                      {r.operator_message && (
                        <div className="rounded-lg bg-raised border border-line px-3 py-2.5 text-[13px]">
                          <div className="text-[12px] text-muted mb-0.5">Operator sees</div>
                          <div>{r.operator_message}</div>
                          {r.next_action && <div className="text-fg2 mt-1">Next: {r.next_action}</div>}
                        </div>
                      )}
                      <ul className="mt-3 flex flex-col gap-1">
                        {r.checks.map((k, i) => (
                          <li key={i} className="text-[13px] flex gap-2">
                            {k.ok ? <Check size={14} strokeWidth={1.5} className="text-pos mt-[3px] shrink-0" /> : <X size={14} strokeWidth={1.5} className="text-neg mt-[3px] shrink-0" />}
                            <span>{k.label}{k.detail && <span className="text-muted"> · {k.detail}</span>}</span>
                          </li>
                        ))}
                      </ul>
                      {r.error && <div className="mt-2 text-[13px] text-neg font-mono">{r.error}</div>}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      ))}
    </main>
  );
}
