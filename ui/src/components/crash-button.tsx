"use client";

import { useActionState } from "react";
import { crashDuringPosting, type Said } from "@/app/actions";
import { Answer, keeping, NameField } from "./form";

export function CrashButton({ name }: { name: string }) {
  const [said, act, pending] = useActionState<Said, FormData>(crashDuringPosting, {});
  return (
    <form className="demo" onSubmit={keeping(act)}>
      <p>
        Demo: send a fresh invoice, then kill the worker after the booking request has left. The
        audit trail shows what happens next.
      </p>
      <NameField name={name} />
      <button disabled={pending}>Kill the worker during a posting</button>
      <Answer said={said} />
    </form>
  );
}
