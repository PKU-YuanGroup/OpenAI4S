import { useState } from "preact/hooks";
import { apiErrorText } from "../../features/customize/api";
import { settingsReadOnly } from "../../features/customize/roles";
import { licT } from "../../features/licensing/copy";
import {
  USE_INTENTS,
  confirmSkill,
  readLicensing,
  setUseIntent,
  type Licensing,
  type UseIntent,
} from "../../features/licensing/licensing";
import { useTabRead } from "./hooks";
import { ActionStatus, Hdr, type ActionNote } from "./ui";
import "./usage.css";

export function LicensingBody({
  data,
  readOnly,
  onChange,
}: {
  data: Licensing;
  readOnly: boolean;
  onChange: (action: () => Promise<Licensing>) => void;
}) {
  return (
    <>
      <fieldset class="lic-intent" disabled={readOnly}>
        <legend class="usage-h">{licT("lic.intent")}</legend>
        {USE_INTENTS.map((intent) => (
          <label key={intent || "unset"} class="lic-choice">
            <input
              type="radio"
              name="lic-intent"
              value={intent}
              checked={data.use_intent === intent}
              onChange={() => onChange(() => setUseIntent(intent as UseIntent))}
            />{" "}
            {licT("lic.intent." + intent)}
          </label>
        ))}
        <div class="usage-note">{licT("lic.intentHelp")}</div>
      </fieldset>
      <h3 class="usage-h">{licT("lic.restricted")}</h3>
      {data.restricted_skills.length ? (
        <ul class="lic-skills">
          {data.restricted_skills.map((skill) => (
            <li key={skill.name + ":" + skill.digest} data-restricted-skill={skill.name} data-restricted-digest={skill.digest}>
              <div>
                <strong>{skill.name}</strong> — {skill.note}
              </div>
              <div class="usage-note">{licT("lic.document", skill.digest.slice(0, 12))}</div>
              <label class="lic-choice">
                <input
                  type="checkbox"
                  checked={skill.confirmed}
                  disabled={readOnly}
                  onChange={(e) =>
                    onChange(() => confirmSkill(skill.name, skill.digest, (e.currentTarget as HTMLInputElement).checked))
                  }
                />{" "}
                {licT("lic.confirm", skill.name)}
              </label>
            </li>
          ))}
        </ul>
      ) : (
        <div class="usage-note">{licT("lic.noneRestricted")}</div>
      )}
      <h3 class="usage-h">{licT("lic.thirdParty")}</h3>
      <div class="usage-scroll" role="region" aria-label={licT("lic.thirdParty")} tabIndex={0}>
        <table class="usage-table" data-third-party="">
          <thead>
            <tr>
              <th scope="col">{licT("lic.name")}</th>
              <th scope="col">{licT("lic.license")}</th>
              <th scope="col">{licT("lic.version")}</th>
              <th scope="col">{licT("lic.usedFor")}</th>
            </tr>
          </thead>
          <tbody>
            {data.third_party.map((row) => (
              <tr key={row.kind + ":" + row.name}>
                <th scope="row">{row.name}</th>
                <td>{row.license || licT("lic.unknown")}</td>
                <td>{row.version || "–"}</td>
                <td>{row.source ? row.used_for + " · " + row.source : row.used_for}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

/** G-97: Settings -> Licensing. Readable by everyone; an admin's to change in team mode. */
export function LicensingTab() {
  const [data, setData] = useState<Licensing | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<ActionNote>(null);
  useTabRead(
    "licensing",
    async (current) => {
      const next = await readLicensing();
      if (current()) setData(next);
    },
    setErr,
  );
  const change = (action: () => Promise<Licensing>) => {
    setNote(null);
    action().then(setData, (e: unknown) => setNote({ text: apiErrorText(e), err: true }));
  };
  return (
    <div class="lic-tab">
      <Hdr title={licT("lic.title")} sub={licT("lic.sub")} />
      {err ? <div class="usage-error">{err}</div> : null}
      {data ? <LicensingBody data={data} readOnly={settingsReadOnly()} onChange={change} /> : null}
      <ActionStatus note={note} />
    </div>
  );
}
