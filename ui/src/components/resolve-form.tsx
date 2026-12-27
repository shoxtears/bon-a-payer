"use client";

import { useActionState } from "react";
import { resolve, type Said } from "@/app/actions";
import { Answer, keeping, NameField } from "./form";

export function ResolveForm({
  id,
  attempt,
  name,
}: {
  id: string;
  attempt: number | null;
  name: string;
}) {
  const [said, act, pending] = useActionState<Said, FormData>(resolve, {});
  return (
    <>
      {attempt !== null && (
        <form className="resolve" onSubmit={keeping(act)}>
          <input type="hidden" name="id" value={id} />
          <input type="hidden" name="attempt" value={attempt} />
          <label>
            Ledger day
            <input name="day" type="date" required />
          </label>
          <label>
            Ledger entry (optional)
            <input name="entry_id" autoComplete="off" aria-describedby="entry-help" />
            <small id="entry-help">
              Only if the ERP holds something else under this reference: the entry that stands for
              this invoice.
            </small>
          </label>
          <label>
            Reason
            <input name="reason" required autoComplete="off" />
          </label>
          <NameField name={name} />
          <button className="primary" disabled={pending}>
            Settle on this ledger
          </button>
        </form>
      )}
      <Answer said={said} />
    </>
  );
}
