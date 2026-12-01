import { PageHeader } from "@/components/page-header";
import { CURRENT_PHASE, moduleFor } from "@/components/navigation";

/** Honest placeholder for a module built in a later phase: no sample data, no dead controls. */
export function UpcomingModule({ href }: { href: string }) {
  const m = moduleFor(href);
  return (
    <>
      <PageHeader title={m.label} description={m.summary} />
      <section className="max-w-2xl rounded-lg border border-line bg-surface">
        <div className="flex items-center gap-3 border-b border-line px-5 py-4">
          <m.icon className="size-5 text-indigo" aria-hidden />
          <p className="font-medium">
            Built in Phase {m.phase}
            <span className="font-normal text-ink-muted">
              {" "}
              ({m.phase - CURRENT_PHASE} phase{m.phase - CURRENT_PHASE === 1 ? "" : "s"} after the current one)
            </span>
          </p>
        </div>
        <ul className="grid gap-2 px-5 py-4 text-ink">
          {m.arriving.map((line) => (
            <li key={line} className="flex gap-3">
              <span aria-hidden className="mt-2.5 h-px w-3 shrink-0 bg-line-strong" />
              {line}
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}
