"use client";

import { useActionState } from "react";
import { setHolder, setName, type Said } from "@/app/actions";
import { Answer, keeping } from "./form";

export function NameForm({ name }: { name: string }) {
  const [said, act, pending] = useActionState<Said, FormData>(setName, {});
  return (
    <form className="name-form" onSubmit={keeping(act)}>
      <label>
        Your name
        <input name="user" defaultValue={name} required maxLength={100} autoComplete="name" />
      </label>
      <button disabled={pending}>Use this name</button>
      <p className="note">There is no login. The name is only a name, kept in this browser.</p>
      <Answer said={said} />
    </form>
  );
}

/** Takes a case or gives it back. Nothing is offered for a case that another person has. */
export function Holder({ id, holder, name }: { id: string; holder: string | null; name: string }) {
  const [said, act, pending] = useActionState<Said, FormData>(setHolder, {});
  return (
    <form className="holding" onSubmit={keeping(act)}>
      <input type="hidden" name="id" value={id} />
      <input type="hidden" name="held" value={holder ? "false" : "true"} />
      <span>{holder ? (holder === name ? "You" : holder) : "Nobody"}</span>
      {name && (!holder || holder === name) && (
        <button disabled={pending}>{holder ? "Give back" : "Take"}</button>
      )}
      <Answer said={said} />
    </form>
  );
}
