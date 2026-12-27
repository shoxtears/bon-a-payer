"use client";

import { useActionState, useState } from "react";
import type { components } from "@/api/schema";
import { review, type Said } from "@/app/actions";
import { Answer, keeping, NameField } from "./form";

type S = components["schemas"];

const FIELDS = [
  ["supplier_id", "Supplier account", "text"],
  ["number", "Invoice number", "text"],
  ["issue_date", "Issue date", "date"],
  ["currency", "Currency (3 letters)", "text"],
  ["total_net", "Total before VAT", "text"],
  ["total_vat", "VAT", "text"],
  ["total_gross", "Total incl. VAT", "text"],
] as const;

export function Decision({ detail, name }: { detail: S["Detail"]; name: string }) {
  const [said, act, pending] = useActionState<Said, FormData>(review, {});
  // The question that was answered. Its form stays away until the API asks another.
  const [answered, setAnswered] = useState<number | null>(null);
  const open = detail.question !== null && !(said.done && answered === detail.question);

  return (
    <section className={open ? "decision open" : "decision"} aria-label="Decision">
      {open && (
        <form
          onSubmit={(event) => {
            setAnswered(detail.question);
            keeping(act)(event);
          }}
        >
          <input type="hidden" name="id" value={detail.summary.id} />
          <input type="hidden" name="question" value={detail.question ?? ""} />
          <details>
            <summary>Correct a value</summary>
            <p className="note">Fill in only what is wrong. Empty fields stay as they are.</p>
            <div className="corrections">
              {FIELDS.map(([key, label, type]) => (
                <label key={key}>
                  {label}
                  <input
                    name={key}
                    type={type}
                    inputMode={key.startsWith("total") ? "decimal" : undefined}
                    placeholder={String(detail.values?.[key] ?? "")}
                  />
                </label>
              ))}
            </div>
          </details>
          <NameField name={name} />
          <div className="decide">
            <label>
              Reason
              <input name="reason" required maxLength={500} autoComplete="off" />
            </label>
            <button name="decision" value="approve" className="primary" disabled={pending}>
              Approve
            </button>
            <button name="decision" value="reject" disabled={pending}>
              Reject
            </button>
          </div>
        </form>
      )}
      <Answer said={said} />
    </section>
  );
}
