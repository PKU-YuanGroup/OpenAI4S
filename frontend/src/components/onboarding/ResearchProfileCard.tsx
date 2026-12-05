import {
  ANSWER_LANGUAGES,
  DATA_KINDS,
  RESEARCH_FIELDS,
  profileT,
  type ResearchProfile,
} from "../../features/onboarding/profile";

/**
 * G-30: three optional questions on the wizard's last step -- the research
 * field, the data usually worked with, and the language for answers. Each is
 * a closed list with "Not saying" first, so leaving them is skipping them.
 * The wizard saves the answers when the project is created or opened.
 */
export function ResearchProfileCard({
  value,
  disabled,
  onChange,
}: {
  value: ResearchProfile;
  disabled: boolean;
  onChange: (next: ResearchProfile) => void;
}) {
  const question = (
    name: keyof ResearchProfile,
    label: string,
    options: readonly string[],
  ) => {
    const id = "onb-profile-" + name;
    return (
      <div class="onb-profile-q" key={name}>
        <label class="skill-lbl" for={id}>
          {label}
        </label>
        <select
          id={id}
          class="cust-input"
          data-onboarding-profile={name}
          value={value[name]}
          disabled={disabled}
          onChange={(e) => onChange({ ...value, [name]: (e.currentTarget as HTMLSelectElement).value })}
        >
          <option value="">{profileT("profile.unset")}</option>
          {options.map((option) => (
            <option value={option} key={option}>
              {profileT(`profile.${name}.${option}`)}
            </option>
          ))}
        </select>
      </div>
    );
  };
  return (
    <section class="onb-profile" aria-labelledby="onb-profile-title" data-onboarding-profile-card="">
      <div id="onb-profile-title" class="onb-profile-title">
        {profileT("profile.title")}
      </div>
      <div class="ds onb-field-note">{profileT("profile.hint")}</div>
      <div class="onb-profile-grid">
        {question("field", profileT("profile.field"), RESEARCH_FIELDS)}
        {question("data", profileT("profile.data"), DATA_KINDS)}
        {question("language", profileT("profile.language"), ANSWER_LANGUAGES)}
      </div>
    </section>
  );
}
