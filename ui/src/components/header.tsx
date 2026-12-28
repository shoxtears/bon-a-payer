import { call, isDemo, type S } from "@/lib/api";
import { myName } from "@/lib/name";
import { Nav } from "./nav";

const MODES: Record<S["Mode"], string> = {
  shadow: "Shadow mode",
  assisted: "Assisted mode",
  automatic: "Automatic mode",
};

export async function Header() {
  const [settings, demo, name] = await Promise.all([
    call<S["SettingsView"]>("/api/settings"),
    isDemo(),
    myName(),
  ]);
  return (
    <header className="top">
      <p className="brand">Bon à payer</p>
      <Nav demo={demo} />
      <p className="state">
        {settings.ok ? (
          <>
            <span>{MODES[settings.data.mode]}</span>
            {settings.data.kill_switch && <strong className="stopped">Kill switch on</strong>}
          </>
        ) : (
          <strong className="stopped">No state from the API</strong>
        )}
        {name && <span className="who">You are {name}</span>}
      </p>
    </header>
  );
}
