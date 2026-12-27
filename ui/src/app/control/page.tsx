import type { Metadata } from "next";
import { KillSwitch, ModeForm, StopForm } from "@/components/control-forms";
import { Failure } from "@/components/failure";
import { call, isDemo, type S } from "@/lib/api";
import { decimal, percent } from "@/lib/format";
import { myName } from "@/lib/name";

export const metadata: Metadata = { title: "Control" };

export default async function Control() {
  const [found, demo, name] = await Promise.all([
    call<S["SettingsView"]>("/api/settings"),
    isDemo(),
    myName(),
  ]);
  if (!found.ok) return <Failure {...found} />;
  const settings = found.data;

  return (
    <div className="narrow">
      <h1>Control</h1>
      <section aria-labelledby="kill">
        <h2 id="kill">Kill switch</h2>
        <KillSwitch on={settings.kill_switch} name={name} />
      </section>

      <section aria-labelledby="mode">
        <h2 id="mode">Mode</h2>
        <ModeForm mode={settings.mode} name={name} />
      </section>

      <section aria-labelledby="dial">
        <h2 id="dial">Dial</h2>
        <p className="note">
          In automatic mode the stop in force sets how much goes through without a person. A failed
          check always holds an invoice, and so does an undecided check on the order, receipt,
          quantity, price, VAT or duplicate. The bound holds for invoices drawn like the calibration
          sample.
        </p>
        {demo && (
          <p className="warning">
            Demo: these thresholds were made from the development set. They certify nothing about
            other invoices.
          </p>
        )}
        {!settings.valid && (
          <div className="warning">
            <p>No stop is certified for the software that is running:</p>
            <ul>
              {settings.differences.map((difference) => (
                <li key={difference}>{difference}</li>
              ))}
            </ul>
          </div>
        )}
        <ul className="stops">
          {settings.stops.map((stop) => {
            const active = Number(stop.alpha) === Number(settings.stop);
            return (
              <li key={stop.alpha} className={stop.available ? undefined : "unavailable"}>
                <h3>
                  At most {percent(stop.alpha)} wrong approvals
                  {active && <span className="in-force">In force</span>}
                </h3>
                {stop.available ? (
                  <dl className="pairs">
                    <div>
                      <dt>Threshold</dt>
                      <dd>at most {stop.threshold} other checks undecided</dd>
                    </div>
                    <div>
                      <dt>Goes through</dt>
                      <dd>
                        {stop.share ? percent(stop.share) : "not reported"}
                        {stop.sample_size != null &&
                          ` of ${decimal(String(stop.sample_size))} calibration invoices`}
                      </dd>
                    </div>
                    <div>
                      <dt>Bound</dt>
                      <dd>
                        {percent(stop.alpha)}, error budget {percent(stop.delta)}
                      </dd>
                    </div>
                  </dl>
                ) : (
                  <p className="why-not">Not available: {stop.reason}</p>
                )}
                {stop.available && !active && <StopForm alpha={stop.alpha} name={name} />}
              </li>
            );
          })}
        </ul>
      </section>
    </div>
  );
}
