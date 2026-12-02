import "./model-defaults.css";
import { useState } from "preact/hooks";
import { api, apiErrorText } from "../../features/customize/api";
import { hint } from "../../features/customize/host";
import { composerT } from "../../features/send/copy";
import { models } from "../../stores/customize";

type Entry = { id: string; name?: string; revision?: number };

/** The saved profiles a profile may fall back to: every other one. */
export function fallbackCandidates(profileId: string, list: Entry[]): Entry[] {
  // `GET /models` lists saved profiles with their revision; the live entry has none.
  return list.filter((entry) => entry.id !== profileId && Number(entry.revision) > 0);
}

/**
 * G-53: a profile's fallback model. When this profile declines a request,
 * returns nothing, or cannot be reached after its retries, the turn continues
 * once on the chosen profile and says so in the transcript.
 */
export function ProfileFallback({ p }: { p: Record<string, unknown> }) {
  const id = typeof p.id === "string" ? p.id : "";
  const [value, setValue] = useState(typeof p.fallback_profile_id === "string" ? p.fallback_profile_id : "");
  const candidates = fallbackCandidates(id, (models.value || []) as Entry[]);
  if (!id || (!candidates.length && !value)) return null;
  return (
    <label class="ds prof-fallback">
      <span class="prof-fallback-l">{composerT("composer2.fallback")}</span>
      <select
        class="cust-input prof-fallback-select"
        value={value}
        title={composerT("composer2.fallbackDesc")}
        onChange={async (e) => {
          const next = (e.target as HTMLSelectElement).value;
          const previous = value;
          setValue(next);
          try {
            await api(`/model-profiles/${encodeURIComponent(id)}`, {
              method: "PATCH",
              body: JSON.stringify({ fallback_profile_id: next }),
            });
            hint(composerT("composer2.fallbackSaved"));
          } catch (error) {
            setValue(previous);
            hint(composerT("composer2.fallbackFailed", apiErrorText(error)), true);
          }
        }}
      >
        <option value="">{composerT("composer2.fallbackNone")}</option>
        {candidates.map((entry) => (
          <option key={entry.id} value={entry.id}>
            {entry.name || entry.id}
          </option>
        ))}
      </select>
    </label>
  );
}
