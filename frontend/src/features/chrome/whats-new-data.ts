/**
 * G-7: the bundled "what's new" notes, keyed by the release that brought them.
 *
 * After an upgrade the first load shows every entry newer than the version
 * this browser last ran and no newer than the one running now. Key an entry
 * with the release it ships in; a key below the shipped version still shows
 * (1.0.3's notes appear when 1.1.0 is the first release that carries them).
 *
 * `pointers` mark a control that moved: a one-time bubble beside it.
 */

export type WhatsNewEntry = {
  items: { en: string; zh: string }[];
  pointers?: { id: string; selector: string; en: string; zh: string }[];
};

export const WHATS_NEW: Record<string, WhatsNewEntry> = {
  "1.0.3": {
    items: [
      {
        en: "Home: once you have sessions the welcome text folds away; the header counts the sessions waiting on you and the memory your kernels hold, and each waiting card says where it is stuck and for how long.",
        zh: "首页：有会话后欢迎语会收起；页头显示等你处理的会话数和内核占用的内存，每张待处理卡片写明卡在哪一步、已等多久。",
      },
      {
        en: "Pin a session from its menu: pinned sessions stay at the top of the sidebar in every project.",
        zh: "可以在会话菜单里置顶会话：置顶的会话在所有项目的侧栏顶部显示。",
      },
      {
        en: "⌘K / Ctrl+K: documentation, the compute monitor, panel tabs and keyboard shortcuts; ⇧↵ mentions a result in your message, ⌘↵ opens it in a new tab, and the search can stay in this project.",
        zh: "⌘K / Ctrl+K：可打开文档、算力监视器、切换右侧面板标签、查看键盘快捷键；⇧↵ 把结果引用到输入框，⌘↵ 在新标签页打开，搜索范围可限定在本项目。",
      },
      {
        en: "Reopening a session says how many messages are new and jumps to where you left off.",
        zh: "重新打开会话时会提示有多少新消息，并可跳到上次读到的位置。",
      },
      {
        en: "Notifications (Settings → General): a desktop notification, a sound or a dot on the tab when a session finishes or needs you while you are in another tab.",
        zh: "通知（设置 → 通用）：在别的标签页时，会话完成或需要你时可用系统通知、提示音或标签页角标提醒。",
      },
    ],
    pointers: [
      {
        id: "lab-tab-moved",
        selector: "#customize-btn",
        en: "The OpenMHS Lab tab now appears once the lab is set up. Settings → General shows or hides it.",
        zh: "OpenMHS 实验室标签现在在实验室准备好后才出现；可在设置 → 通用里显示或隐藏。",
      },
    ],
  },
};
