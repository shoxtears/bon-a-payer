import type { components } from "@/api/schema";
import { time } from "@/lib/format";
import { actionName } from "@/lib/text";

type Entry = components["schemas"]["AuditEntry"];

/** The one thing worth reading in an entry. */
function said({ action, data }: Entry): string {
  const nested = (key: string, field: string): unknown =>
    (data[key] as Record<string, unknown> | undefined)?.[field];
  const found =
    action === "decided"
      ? nested("decision", "outcome") === "approve"
        ? "may be posted without a person"
        : "needs a person"
      : (nested("review", "reason") ??
        (data.detail || data.reason || data.entry || data.signal || data.reference));
  return typeof found === "string" ? found : "";
}

export function Timeline({ events }: { events: Entry[] }) {
  return (
    <ol className="timeline">
      {events.map((entry) => (
        <li key={entry.id} className={entry.action === "worker lost" ? "lost" : undefined}>
          <time dateTime={entry.at}>{time(entry.at, true)}</time>
          <div>
            <p>
              <strong>{actionName(entry.action)}</strong> <span className="actor">{entry.actor}</span>
            </p>
            {said(entry) && <p className="said">{said(entry)}</p>}
          </div>
        </li>
      ))}
    </ol>
  );
}
