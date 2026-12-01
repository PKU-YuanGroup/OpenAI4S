/**
 * G-30: the optional "about your work" answers from first-run setup -- the
 * research field, the data usually worked with, and the preferred language.
 * The server keeps them (`PUT /onboarding/profile`, read back in
 * `GET /onboarding` as `research_profile`); on a single-user install it also
 * keeps them as one memory labelled as the user's own. Here they only order
 * the example sessions and starter prompts.
 *
 * Kept free of wizard and API imports: the empty session imports it.
 */
import { signal } from "@preact/signals";
import { copyLookup } from "../../i18n/copy";

export const RESEARCH_FIELDS = [
  "biology",
  "chemistry",
  "clinical",
  "cs_ml",
  "materials",
  "mathematics",
  "physics",
  "social_science",
  "engineering",
  "other",
] as const;
export type ResearchField = (typeof RESEARCH_FIELDS)[number];

export const DATA_KINDS = [
  "tables",
  "sequences",
  "images",
  "spectra",
  "structures",
  "time_series",
  "text",
  "survey",
  "other",
] as const;
export type DataKind = (typeof DATA_KINDS)[number];

export const ANSWER_LANGUAGES = ["en", "zh"] as const;

export type ResearchProfile = { field: string; data: string; language: string };

export const EMPTY_PROFILE: ResearchProfile = { field: "", data: "", language: "" };

/** The answers this reader saved; empty until `GET /onboarding` said. */
export const researchProfile = signal<ResearchProfile>(EMPTY_PROFILE);

function pick(value: unknown, allowed: readonly string[]): string {
  return typeof value === "string" && allowed.includes(value) ? value : "";
}

/** The answers from a payload; anything outside the vocabularies is unsaid. */
export function sanitizeResearchProfile(raw: unknown): ResearchProfile {
  const row = raw && typeof raw === "object" && !Array.isArray(raw) ? (raw as Record<string, unknown>) : {};
  return {
    field: pick(row.field, RESEARCH_FIELDS),
    data: pick(row.data, DATA_KINDS),
    language: pick(row.language, ANSWER_LANGUAGES),
  };
}

export function hasAnswers(profile: ResearchProfile): boolean {
  return !!(profile.field || profile.data || profile.language);
}

export function sameProfile(a: ResearchProfile, b: ResearchProfile): boolean {
  return a.field === b.field && a.data === b.data && a.language === b.language;
}

/** Something offered to a researcher, tagged with the fields and data it suits. */
export type Ranked = { fields?: readonly string[]; data?: readonly string[] };

/**
 * `items` with the ones for this researcher first: their field, then their
 * kind of data, then the rest. Stable, so the authored order is kept inside
 * each group, and unchanged when nothing was answered.
 */
export function rankByProfile<T extends Ranked>(items: readonly T[], profile: ResearchProfile): T[] {
  if (!profile.field && !profile.data) return [...items];
  const score = (item: T) =>
    (profile.field && item.fields?.includes(profile.field) ? 2 : 0) +
    (profile.data && item.data?.includes(profile.data) ? 1 : 0);
  return items
    .map((item, index) => ({ item, index, score: score(item) }))
    .sort((a, b) => b.score - a.score || a.index - b.index)
    .map((row) => row.item);
}

export const profileT = copyLookup({
  en: {
    "profile.title": "About your work (optional)",
    "profile.hint":
      "Three quick questions that put the examples and starter prompts for your work first. When OpenAI4S runs for one person, the answers are also kept as a memory labelled as yours, so the agent knows them; they are sent nowhere else. Leave them empty to skip.",
    "profile.field": "Research field",
    "profile.data": "Data you usually work with",
    "profile.language": "Language for answers",
    "profile.unset": "Not saying",
    "profile.saveFailed": "Your answers about your work were not saved: {0}",
    "profile.field.biology": "Biology and life sciences",
    "profile.field.chemistry": "Chemistry",
    "profile.field.clinical": "Clinical and medical research",
    "profile.field.cs_ml": "Computer science and machine learning",
    "profile.field.materials": "Materials science",
    "profile.field.mathematics": "Mathematics",
    "profile.field.physics": "Physics",
    "profile.field.social_science": "Social sciences",
    "profile.field.engineering": "Engineering",
    "profile.field.other": "Another field",
    "profile.data.tables": "Tables and spreadsheets",
    "profile.data.sequences": "DNA, RNA or protein sequences",
    "profile.data.images": "Images and microscopy",
    "profile.data.spectra": "Spectra and instrument signals",
    "profile.data.structures": "Molecules and 3D structures",
    "profile.data.time_series": "Time series",
    "profile.data.text": "Documents and literature",
    "profile.data.survey": "Surveys and questionnaires",
    "profile.data.other": "Other data",
    "profile.language.en": "English",
    "profile.language.zh": "Chinese (中文)",
  },
  zh: {
    "profile.title": "关于你的研究（可选）",
    "profile.hint":
      "三个小问题，用来把适合你研究的示例和起始提示排在前面。OpenAI4S 只供一个人使用时，答案还会保存为一条标为「你写的」的记忆，让智能体知道；不会发送到其他任何地方。不想回答就留空。",
    "profile.field": "研究领域",
    "profile.data": "常用的数据类型",
    "profile.language": "回答使用的语言",
    "profile.unset": "不填",
    "profile.saveFailed": "关于你研究的回答没有保存：{0}",
    "profile.field.biology": "生物与生命科学",
    "profile.field.chemistry": "化学",
    "profile.field.clinical": "临床与医学研究",
    "profile.field.cs_ml": "计算机科学与机器学习",
    "profile.field.materials": "材料科学",
    "profile.field.mathematics": "数学",
    "profile.field.physics": "物理",
    "profile.field.social_science": "社会科学",
    "profile.field.engineering": "工程",
    "profile.field.other": "其他领域",
    "profile.data.tables": "表格与电子表格",
    "profile.data.sequences": "DNA、RNA 或蛋白质序列",
    "profile.data.images": "图像与显微照片",
    "profile.data.spectra": "光谱与仪器信号",
    "profile.data.structures": "分子与三维结构",
    "profile.data.time_series": "时间序列",
    "profile.data.text": "文档与文献",
    "profile.data.survey": "问卷与调查",
    "profile.data.other": "其他数据",
    "profile.language.en": "英文（English）",
    "profile.language.zh": "中文",
  },
});
