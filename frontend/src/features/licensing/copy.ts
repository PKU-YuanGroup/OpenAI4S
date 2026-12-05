import { copyLookup } from "../../i18n/copy";

/** G-97: Settings -> Licensing. */
export const licT = copyLookup({
  en: {
    "lic.title": "Licensing",
    "lic.sub":
      "What the work is for, and the licences of what OpenAI4S ships. The intended use decides how a skill whose model or data licence restricts commercial use is offered.",
    "lic.intent": "Intended use",
    "lic.intent.non_commercial": "Non-commercial (research, teaching)",
    "lic.intent.commercial": "Commercial",
    "lic.intent.": "Not said",
    "lic.intentHelp":
      "With Commercial chosen, a restricted skill is not loaded, and its helpers cannot be imported in a kernel, until you confirm here that you hold a licence for it. A kernel that is already running takes a confirmation when it restarts. Otherwise it loads with a notice.",
    "lic.restricted": "Skills with a commercial-use restriction",
    "lic.noneRestricted": "No installed skill declares a commercial-use restriction.",
    "lic.confirm": "I hold a licence that allows commercial use of {0}",
    "lic.document": "For this version of its SKILL.md ({0}); a changed one asks again.",
    "lic.thirdParty": "Third-party licences",
    "lic.name": "Component",
    "lic.license": "Licence",
    "lic.version": "Version",
    "lic.usedFor": "Used for",
    "lic.unknown": "not recorded",
  },
  zh: {
    "lic.title": "许可",
    "lic.sub": "这些工作的用途，以及 OpenAI4S 随附内容的许可。所选用途决定：模型或数据许可限制商用的技能如何提供。",
    "lic.intent": "用途",
    "lic.intent.non_commercial": "非商用（研究、教学）",
    "lic.intent.commercial": "商用",
    "lic.intent.": "未说明",
    "lic.intentHelp":
      "选择「商用」后，受限技能需要你在这里确认持有相应许可才会加载，它的辅助代码也才能在内核里导入；已经在运行的内核要重启后才会用上这个确认。其他情况下加载时附带许可提示。",
    "lic.restricted": "有商用限制的技能",
    "lic.noneRestricted": "已安装的技能里没有声明商用限制的。",
    "lic.confirm": "我持有允许商用 {0} 的许可",
    "lic.document": "针对它这一版的 SKILL.md（{0}）；文档改动后需要重新确认。",
    "lic.thirdParty": "第三方许可",
    "lic.name": "组件",
    "lic.license": "许可",
    "lic.version": "版本",
    "lic.usedFor": "用途",
    "lic.unknown": "未记录",
  },
});
