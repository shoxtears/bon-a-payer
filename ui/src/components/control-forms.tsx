"use client";

import { useActionState, useState } from "react";
import type { components } from "@/api/schema";
import { changeSettings, type Said } from "@/app/actions";
import { Answer, keeping, NameField } from "./form";

type Mode = components["schemas"]["Mode"];

const MODES: [Mode, string, string][] = [
  ["shadow", "Shadow", "Invoices are read and checked. Nothing is posted."],
  ["assisted", "Assisted", "Every invoice waits for a person."],
  ["automatic", "Automatic", "What passes the checks at the dial's stop is posted without a person."],
];

const useSettings = () => useActionState<Said, FormData>(changeSettings, {});

export function KillSwitch({ on, name }: { on: boolean; name: string }) {
  const [said, act, pending] = useSettings();
  const [asking, setAsking] = useState(false);

  return (
    <div className={on ? "kill on" : "kill"}>
      <p>
        <strong>{on ? "On. Nothing is sent to the ERP." : "Off."}</strong>{" "}
        {!on && "While it is on, nothing is sent to the ERP, not even after an approval."}
      </p>
      {asking ? (
        <form
          onSubmit={(event) => {
            keeping(act)(event);
            setAsking(false);
          }}
        >
          <input type="hidden" name="kill_switch" value={on ? "off" : "on"} />
          <label>
            Your name
            <input name="user" defaultValue={name} required maxLength={100} autoFocus />
          </label>
          <div className="buttons">
            <button className={on ? "primary" : "danger"} disabled={pending}>
              {on ? "Confirm: allow posting again" : "Confirm: stop all posting"}
            </button>
            <button type="button" onClick={() => setAsking(false)}>
              Cancel
            </button>
          </div>
        </form>
      ) : (
        <button type="button" className={on ? undefined : "danger"} onClick={() => setAsking(true)}>
          {on ? "Turn the kill switch off" : "Turn the kill switch on"}
        </button>
      )}
      <Answer said={said} />
    </div>
  );
}

export function ModeForm({ mode, name }: { mode: Mode; name: string }) {
  const [said, act, pending] = useSettings();
  return (
    <form onSubmit={keeping(act)}>
      <fieldset>
        <legend className="visually-hidden">Mode</legend>
        {MODES.map(([value, label, what]) => (
          <label key={value} className="choice">
            <input type="radio" name="mode" value={value} defaultChecked={value === mode} />
            <span>
              <strong>{label}</strong> {what}
            </span>
          </label>
        ))}
      </fieldset>
      <NameField name={name} />
      <button disabled={pending}>Set mode</button>
      <Answer said={said} />
    </form>
  );
}

export function StopForm({ alpha, name }: { alpha: string; name: string }) {
  const [said, act, pending] = useSettings();
  return (
    <form onSubmit={keeping(act)}>
      <input type="hidden" name="stop" value={alpha} />
      <NameField name={name} />
      <button disabled={pending}>Use this stop</button>
      <Answer said={said} />
    </form>
  );
}
