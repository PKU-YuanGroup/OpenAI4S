import { copyLookup } from "../../i18n/copy";
import { LANG } from "../../i18n/runtime";

/** G-29: the example sessions from other fields, and per-field starters. */
export const examplesT = copyLookup({
  en: {
    "examples.title": "Examples from other fields",
    "examples.hint":
      "Five short analyses outside biology. Each runs its code on this computer in a new session of this project: no model is called and no data leaves the machine. Each draws one figure when matplotlib is installed, and keeps its table either way.",
    "examples.run": "Add these examples",
    "examples.running": "Running the examples…",
    "examples.open": "Open",
    "examples.notYet": "Not added yet",
    "examples.failed": "The examples could not be added: {0}",
    "examples.field.chemistry": "Chemistry",
    "examples.field.clinical": "Clinical research",
    "examples.field.physics": "Physics",
    "examples.field.social_science": "Social science",
    "examples.field.engineering": "Engineering",
  },
  zh: {
    "examples.title": "其他学科的示例",
    "examples.hint":
      "五个生物学以外的小分析。每个都在这台电脑上、在本项目的新会话里运行代码：不调用模型，数据也不离开本机。装有 matplotlib 时各画一张图，没有时也保留计算出的表。",
    "examples.run": "添加这些示例",
    "examples.running": "正在运行示例…",
    "examples.open": "打开",
    "examples.notYet": "尚未添加",
    "examples.failed": "无法添加示例：{0}",
    "examples.field.chemistry": "化学",
    "examples.field.clinical": "临床研究",
    "examples.field.physics": "物理",
    "examples.field.social_science": "社会科学",
    "examples.field.engineering": "工程",
  },
});

export type Starter = {
  title: string;
  prompt: string;
  fields?: readonly string[];
  data?: readonly string[];
};

/**
 * G-29: one starter prompt per field the examples and the "about your work"
 * questions name. They follow the four general starters; `rankByProfile`
 * moves the researcher's own field to the front.
 */
export function fieldStarters(): Starter[] {
  const en = LANG !== "zh";
  return [
    {
      title: en ? "Fit a titration or calibration curve" : "拟合滴定或校准曲线",
      prompt: en
        ? "Fit my titration (or calibration) data, find the equivalence point or the linear range, and plot the curve with its fit and residuals."
        : "拟合我的滴定（或校准）数据，找出当量点或线性范围，并画出曲线、拟合结果和残差。",
      fields: ["chemistry", "materials"],
      data: ["spectra", "tables"],
    },
    {
      title: en ? "Survival analysis" : "生存分析",
      prompt: en
        ? "Estimate Kaplan-Meier curves for the groups in my uploaded table, compare them with a log-rank test, and fit a Cox model with the covariates I name."
        : "用我上传的表估计各组的 Kaplan-Meier 曲线，用 log-rank 检验比较各组，并用我指定的协变量拟合 Cox 模型。",
      fields: ["clinical"],
      data: ["tables", "time_series"],
    },
    {
      title: en ? "Simulate a physical system" : "模拟一个物理系统",
      prompt: en
        ? "Write and run a numerical simulation of the system I describe, check it against a case with a known exact solution, and plot the results."
        : "为我描述的系统编写并运行数值模拟，用一个有精确解的情形检验它，并画出结果。",
      fields: ["physics", "mathematics", "engineering"],
      data: ["time_series"],
    },
    {
      title: en ? "Analyse survey responses" : "分析问卷数据",
      prompt: en
        ? "Clean my survey export, summarise each question, compare groups with appropriate tests, and report effect sizes with confidence intervals."
        : "清洗我导出的问卷数据，汇总每道题，用合适的检验比较各组，并报告效应量及其置信区间。",
      fields: ["social_science", "clinical"],
      data: ["survey", "tables"],
    },
    {
      title: en ? "Frequency response of a signal" : "信号的频率响应",
      prompt: en
        ? "Load my time-series signal, compute its spectrum, design a filter that removes the noise band I name, and plot the signal before and after."
        : "读取我的时间序列信号，计算频谱，设计一个滤除我指定噪声频段的滤波器，并画出滤波前后的信号。",
      fields: ["engineering", "physics"],
      data: ["time_series", "spectra"],
    },
    {
      title: en ? "Train and evaluate a model" : "训练并评估模型",
      prompt: en
        ? "Train a baseline model on my table, evaluate it with cross-validation, and report the metrics with a confusion matrix or residual plot."
        : "用我的表训练一个基线模型，用交叉验证评估，并给出指标和混淆矩阵或残差图。",
      fields: ["cs_ml"],
      data: ["tables", "images", "text"],
    },
  ];
}
