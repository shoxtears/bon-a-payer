"use client";

import { startTransition, type FormEvent } from "react";
import type { Said } from "@/app/actions";

/** What the last action was told. Errors carry the API's own sentence. */
export function Answer({ said }: { said: Said }) {
  return (
    <>
      <p className="error" role="alert">
        {said.error}
      </p>
      <p className="done" role="status">
        {said.done}
      </p>
    </>
  );
}

/** Only asked while no name is known. */
export function NameField({ name }: { name: string }) {
  if (name) return null;
  return (
    <label>
      Your name
      <input name="user" autoComplete="name" maxLength={100} required />
    </label>
  );
}

/**
 * ``onSubmit`` for a form that keeps what was typed when the answer is a refusal; React empties
 * a form that has an ``action``.
 */
export function keeping(act: (data: FormData) => void) {
  return (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const submitter = (event.nativeEvent as SubmitEvent).submitter;
    const data = new FormData(event.currentTarget, submitter);
    startTransition(() => act(data));
  };
}
