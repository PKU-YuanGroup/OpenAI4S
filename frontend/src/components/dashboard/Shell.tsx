import { useEffect } from "preact/hooks";
import { stripBase } from "../../base-path";
import { HistoryLoadStatus } from "../../features/messages/components";
import { finishArtifactsBoot } from "../../features/artifacts/boot";
import { bindWorkbench } from "../../features/sessions/boot";
import { routesToWorkspace } from "../../features/sessions/dom";
import { projectFilesCopy, projectInstructionsCopy } from "../../features/sessions/copy";
import { browseTypedProjectFolder } from "../../features/sessions/projects";
import { callLane } from "../../features/send/host";
import { TeamChip } from "../../features/chrome/team-chip";
import { ComputeSummary } from "../../features/compute/Summary";
import { a11yT, skipToContent } from "../../features/chrome/a11y-copy";
import { cmdT } from "../../features/chrome/commands-copy";
import { DOCS_URL } from "../../features/chrome/docs";
import { DashHeroText } from "./DashHero";
import { DashComputeCount } from "./DashCounts";
import { ModelKeyNotice, ModelSelect } from "./ModelSelect";
import "./dashboard.css";

/**
 * The standard-profile readiness banner. `renderEnvironmentReadinessBanner`
 * fills and shows every node of this class; the legacy shell painted one on
 * the dashboard and one above the conversation, and this one painted neither,
 * so the banner the send lane kept updating was never on the page.
 *
 * A plain function, not a component: the Shell's own tests walk the returned
 * tree, and a component boundary would hide these nodes from them.
 */
function readinessBanner() {
  return (
    <div class="environment-readiness-banner hidden" role="status" aria-live="polite">
      <div class="environment-readiness-copy">
        <strong data-environment-readiness-title="" />
        <span data-environment-readiness-summary="" />
      </div>
      <button
        class="outline-btn small"
        data-open-environment-readiness=""
        type="button"
        onClick={() => callLane("openCust", "compute")}
      />
    </div>
  );
}

export function Shell() {
  useEffect(() => {
    void finishArtifactsBoot(bindWorkbench());
  }, []);
  // The first view waits for the locale chunks. Painting the dashboard in the
  // meantime put a deep link on the wrong screen for the whole wait, so a path
  // the router will open in the workspace starts with neither view shown and
  // a neutral indicator instead. `dashboard.css` hides the indicator as soon
  // as either view is revealed, whichever code path reveals it.
  //
  // The Shell repaints on a language switch. By then the router keeps the
  // address and the visible view in step, so deciding again from the address
  // agrees with it; but nothing below may bind a value the router writes:
  // `#conv-title` takes a `defaultValue`, or a repaint would reset the name.
  const pendingRoute =
    typeof location !== "undefined" && routesToWorkspace(stripBase(String(location.pathname || "")));

  return (
    <>
      <div id="conn-banner" role="status" aria-live="polite" hidden />
      <a class="skip-link" href="#messages" onClick={skipToContent}>
        {a11yT("a11y.skip")}
      </a>
      <div id="dashboard" class={pendingRoute ? "dashboard hidden" : "dashboard"}>
        <header class="dash-head">
          <div class="dash-brand">
            <div class="wordmark">
              <span class="wm-title">OpenAI4S</span>
              <span class="wm-beta">Beta</span>
            </div>
            <span id="dash-running-count" class="running-count hidden" />
            {/* G-35: sessions waiting on the person (sessions/dashboard.ts) and kernel memory. */}
            <span id="dash-waiting-count" class="dash-count waiting hidden" />
            <DashComputeCount />
          </div>
          <div class="dash-actions">
            <div class="lang-seg" role="group" aria-label="Language / 语言">
              <button class="lang-btn" data-lang="zh" type="button">
                中文
              </button>
              <button class="lang-btn" data-lang="en" type="button">
                EN
              </button>
            </div>
            <button
              id="dash-theme"
              class="icon-ghost lg"
              data-i18n-title="theme.toggle"
              title="主题"
              data-icon="moon"
              data-icon-size="20"
              aria-label="Theme"
              type="button"
            />
            <button
              id="dash-settings"
              class="icon-ghost lg"
              data-i18n-title="common.settings"
              title="设置"
              data-icon="settings"
              data-icon-size="20"
              type="button"
            />
            <TeamChip placement="dash" />
          </div>
        </header>
        {/* G-7: a newer release and the command that installs it (chrome/whats-new.ts). */}
        <div id="update-banner" class="update-banner hidden" role="status" />
        {/* The attention stream (features/attention/boot.ts) mounts beside the
            headline, as the hero's second column. */}
        <section class="dash-hero">
          <div class="dash-hero-copy">
            <DashHeroText />
            <div class="dash-hero-actions">
              <button id="dash-new-project" class="solid-btn" type="button">
                <span class="ic" data-icon="plus" data-icon-size="16" />
                <span data-i18n="palette.action.newProject">New project</span>
              </button>
              <button id="dash-import-session" class="outline-btn" type="button">
                <span class="ic" data-icon="cloud-upload" data-icon-size="16" />
                <span data-i18n="sessionPackage.import">Import session</span>
              </button>
              <input
                id="session-package-input"
                type="file"
                accept=".zip,.openai4s-session.zip,application/vnd.openai4s.session+zip"
                style="display:none"
              />
            </div>
          </div>
        </section>
        {readinessBanner()}
        <section id="dash-running" class="dash-running hidden" />
        <div class="dash-grid">
          <section class="dash-col">
            <div class="col-title">
              <span class="ci" data-icon="box" data-icon-size="18" />{" "}
              <span data-i18n="dash.col.projects">Projects</span>
            </div>
            <input
              id="dash-project-search"
              type="search"
              data-i18n-ph="palette.action.search"
              placeholder="Search"
              autocomplete="off"
              spellcheck={false}
              aria-controls="dash-projects"
              style="width:100%;margin:0 0 8px;box-sizing:border-box"
            />
            <div id="dash-projects" class="dash-card" />
          </section>
          <section class="dash-col sessions">
            <div class="col-title">
              <span class="ci" data-icon="clock" data-icon-size="18" />{" "}
              <span data-i18n="dash.col.recentSessions">Recent sessions</span>
            </div>
            <div id="dash-sessions" class="dash-card" />
          </section>
        </div>
      </div>

      <div id="workspace" class="workspace hidden">
        <aside id="sidebar">
          <div class="side-top">
            <button
              id="back-home"
              class="icon-ghost"
              data-i18n-title="palette.action.backHome"
              title="返回主页"
              data-icon="arrow-left"
              data-icon-size="20"
              type="button"
            />
            <button id="proj-btn" class="proj-name" type="button">
              <span id="proj-current" data-i18n="proj.fallbackName">
                项目
              </span>
              <span class="chev" data-icon="chevron-down" data-icon-size="16" />
            </button>
            <button
              id="sidebar-collapse"
              class="icon-ghost"
              data-i18n-title="ws.sidebar.collapse"
              title="收起侧栏"
              data-icon="panel-left"
              data-icon-size="20"
              type="button"
            />
          </div>
          <div id="proj-folder-path" class="project-source-path hidden" />
          <div id="proj-menu" class="proj-menu hidden" role="menu" />
          <nav class="side-nav">
            <button id="search-btn" class="side-nav-item" type="button">
              <span class="ic" data-icon="search" data-icon-size="16" />
              <span data-i18n="palette.action.search">Search</span>
            </button>
            <button id="new-session" class="side-nav-item" type="button">
              <span class="ic" data-icon="plus" data-icon-size="16" />
              <span data-i18n="ws.nav.new">New</span>
            </button>
            <button id="customize-btn" class="side-nav-item" type="button">
              <span class="ic" data-icon="sliders" data-icon-size="16" />
              <span data-i18n="common.settings">Settings</span>
            </button>
            <button id="files-btn" class="side-nav-item" type="button">
              <span class="ic" data-icon="files" data-icon-size="16" />
              <span data-i18n="ws.nav.files">Files</span>
            </button>
            {/* G-73: running kernels and their memory; opens the kernel monitor. */}
            <ComputeSummary />
          </nav>
          <div id="session-list" class="session-list" />
          <div class="side-foot">
            <button
              id="ws-theme"
              class="icon-ghost"
              data-i18n-title="theme.toggle"
              title="主题"
              data-icon="moon"
              data-icon-size="20"
              aria-label="Theme"
              type="button"
            />
            <TeamChip placement="side" />
            {/* G-43: the documentation, in a new tab. */}
            <a
              id="ws-docs"
              class="icon-ghost"
              href={DOCS_URL}
              target="_blank"
              rel="noopener noreferrer"
              title={cmdT("cmd.docsTip")}
              aria-label={cmdT("cmd.docs")}
              data-icon="book"
              data-icon-size="20"
            />
            <div class="lang-seg" role="group" aria-label="Language / 语言">
              <button class="lang-btn" data-lang="zh" type="button">
                中文
              </button>
              <button class="lang-btn" data-lang="en" type="button">
                EN
              </button>
            </div>
          </div>
        </aside>

        <main id="main">
          <div id="conv-view">
            <div class="conv-head">
              <button
                id="sidebar-reopen"
                class="icon-ghost hidden"
                data-i18n-title="ws.sidebar.expand"
                title="展开侧栏"
                data-icon="panel-left"
                data-icon-size="20"
                type="button"
              />
              {/* M-41: the open session's name, renamable in place. This bar
                  never held more than one session, so it is no longer drawn
                  as tabs: no "New session" pseudo-tab beside it (New is in
                  the sidebar) and no × that only went Home. */}
              <div class="tabbar" id="tabbar">
                <div class="conv-title-wrap" id="tab-session">
                  <input
                    id="conv-title"
                    class="conv-title"
                    size={24}
                    defaultValue="会话"
                    data-i18n-val="conv.title.default"
                    spellcheck={false}
                    data-i18n-title="conv.title.rename"
                    title="重命名会话（回车保存）"
                  />
                </div>
              </div>
              <div class="conv-head-actions">
                {/* G-64: where the session's plan is ("Plan · step 3 of 5");
                    opens it (send/planChip.ts). */}
                <button id="plan-chip" class="plan-chip hidden" type="button" />
                {/* The session's token use so far (send/progress.ts); opens the
                    usage breakdown. */}
                <button id="session-usage" class="session-usage hidden" type="button" />
                <button
                  id="session-menu-btn"
                  class="icon-ghost"
                  data-i18n-title="session.menu.tip"
                  title="会话操作"
                  data-icon="more-horizontal"
                  data-icon-size="16"
                  type="button"
                />
                <button
                  id="dock-toggle"
                  class="icon-ghost"
                  data-i18n-title="conv.dockToggle"
                  title="侧栏面板"
                  data-icon="panel-right"
                  data-icon-size="16"
                  type="button"
                />
              </div>
            </div>
            {readinessBanner()}
            <HistoryLoadStatus />
            {/* G-38: "N new since you were here" (sessions/read-cursor.ts). */}
            <div id="read-cursor" class="read-cursor hidden" role="status" aria-live="polite" />
            <div id="messages" class="messages" />
            <div class="composer-wrap">
              <button
                id="jump-pill"
                class="jump-pill hidden"
                data-i18n-title="conv.jumpLast"
                title="跳到最后一条"
                type="button"
              >
                <span class="ic" data-icon="chevron-down" data-icon-size="16" />
                <span class="jp-lbl" data-i18n="conv.jumpLastLabel">
                  最新
                </span>
              </button>
              {/* Background cells still running in this session, each with its
                  own Stop (send/background.ts). */}
              <div id="bg-strip" class="bg-strip hidden" />
              {/* `renderQueueStrip` lists queued follow-ups here, above the card
                  they were typed in, so a queued row never lands where the
                  Stop or Send button was a moment ago. */}
              <div id="queue-strip" class="queue-strip hidden" />
              <div class="notebook">
                <div class="nb-tray">
                  <div class="nb-head">
                    <span class="ic" data-icon="notebook" data-icon-size="16" />{" "}
                    <span data-i18n="dock.tab.notebook">Notebook</span>
                  </div>
                </div>
                <div class="nb-card">
                  {/* `updateAnnotBadge` paints the pinned-comment chip here.
                      Open comments ride along with the next message whether or
                      not this node exists, so without it they were sent with
                      nothing on screen saying so and no way to discard them. */}
                  <div id="annot-bar" class="annot-bar hidden" />
                  {/* Files chosen with + / paste / drop, until the message
                      they go with is sent (chrome/attachments.ts, M-10). */}
                  <div id="composer-attachments" class="composer-attach hidden" />
                  {/* "Run in Notebook" for a code block pasted into the
                      composer, while manual cells are on (notebook/pasted.ts,
                      SYNC-15). */}
                  <div id="composer-run" class="composer-attach composer-run hidden" />
                  <textarea
                    id="composer"
                    rows={1}
                    data-i18n-ph="composer.placeholder"
                    placeholder="Ask anything — @ for artifacts, # for sessions, / for skills, ⌘K to search…"
                  />
                  <div class="nb-foot">
                    <div class="nb-left">
                      <button
                        id="attach-btn"
                        class="nb-icon"
                        data-i18n-title="composer.addToMessage"
                        title="添加到消息"
                        data-icon="plus"
                        data-icon-size="20"
                        type="button"
                      />
                      <input type="file" id="file-input" style="display:none" multiple />
                      <button
                        id="session-options-btn"
                        class="nb-icon"
                        data-i18n-title="composer.sessionOptions"
                        title="会话选项"
                        data-icon="sliders"
                        data-icon-size="18"
                        type="button"
                      />
                      {/* Switched on from the session options menu; while a
                          mode is on its chip stays here, saying so, and a
                          click turns it off (send.ts bindComposer). */}
                      <button id="plan-toggle" class="nb-mode hidden" type="button">
                        <span class="ic" data-icon="grid" data-icon-size="14" />
                        <span data-i18n="composer.planMode">计划模式</span>
                        <span class="ic nb-mode-x" data-icon="x" data-icon-size="12" />
                      </button>
                      <button id="explore-toggle" class="nb-mode hidden" type="button">
                        <span class="ic" data-icon="compass" data-icon-size="14" />
                        <span data-i18n="composer.exploreMode">自主探索</span>
                        <span class="ic nb-mode-x" data-icon="x" data-icon-size="12" />
                      </button>
                      {/* `bindMic` looks this up at boot. With the tools on the
                          left rather than where legacy had it, so the composer
                          still ends in the send button. */}
                      <button
                        id="mic-btn"
                        class="nb-icon"
                        data-i18n-title="composer.voice"
                        title="语音输入"
                        data-icon="mic"
                        data-icon-size="20"
                        type="button"
                      />
                    </div>
                    <div class="nb-right">
                      {/* How long the running turn has been going (send/progress.ts). */}
                      <span id="turn-clock" class="turn-clock hidden" role="timer" aria-live="off" />
                      {/* Shown beside Send while a turn runs, never in its
                          place: Send stays clickable and queues the draft. */}
                      <button
                        id="cancel-btn"
                        class="nb-icon hidden"
                        data-i18n-title="nb.kernel.stopLabel"
                        title="停止"
                        data-icon="stop-square"
                        data-icon-size="18"
                        type="button"
                      />
                      <ModelKeyNotice />
                      <div class="nb-model">
                        <ModelSelect />
                        <span class="ic" data-icon="chevron-down" data-icon-size="14" />
                      </div>
                      <button
                        id="send-btn"
                        class="nb-send"
                        type="button"
                        title="Send"
                        aria-label="Send"
                        data-icon="arrow-up"
                        data-icon-size="16"
                      />
                      {/* G-46: "Plan first" and "Ask a side question"; Send
                          itself is unchanged (send/sendMenu.ts). */}
                      <button
                        id="send-menu-btn"
                        class="nb-send-more"
                        type="button"
                        data-icon="chevron-down"
                        data-icon-size="14"
                      />
                    </div>
                  </div>
                </div>
              </div>
              <div id="composer-refs" class="composer-refs hidden" />
              <div
                class="composer-hint"
                id="composer-hint"
                role="status"
                aria-live="polite"
              />
            </div>
          </div>
        </main>

        <aside id="rightdock" class="rightdock collapsed">
          <div class="dock-head">
            <div class="dock-tabs" id="dock-tabs" />
            <div class="dock-head-actions">
              <button
                id="dock-collapse"
                class="icon-ghost"
                data-i18n-title="dock.collapse"
                title="收起"
                data-icon="x"
                data-icon-size="16"
                type="button"
              />
            </div>
          </div>
          <div class="dock-body">
            <div id="dock-viewer" class="dock-pane" />
            <div id="dock-notebook" class="dock-pane hidden" />
            <div id="dock-lab" class="dock-pane hidden" />
            <div id="dock-timeline" class="dock-pane hidden" aria-live="polite" />
            {/* G-62: the approved plan as a document (send/planDoc.ts). */}
            <div id="dock-plan" class="dock-pane hidden" />
            <div id="dock-compute" class="dock-pane hidden" />
            <div id="dock-files" class="dock-pane hidden">
              <div class="files-head">
                <span data-i18n="dock.files.heading">Files · Artifacts</span>
                <span id="results-count" class="count">
                  0
                </span>
              </div>
              <div id="results-list" class="files-grid" />
            </div>
          </div>
          {/* The status line again, where the dock covers it (sessions/chrome.ts). */}
          <div id="dock-hint" class="composer-hint dock-hint" />
        </aside>
      </div>

      <div id="route-loading" class="route-loading" role="status" hidden={!pendingRoute}>
        <span class="spin" data-icon="loader" data-icon-size="20" aria-hidden="true" />
        <span class="route-loading-label" data-i18n="common.loading">
          Loading…
        </span>
      </div>

      <div id="modal" class="modal hidden" role="dialog" aria-modal="true" aria-labelledby="modal-title">
        <div class="modal-box">
          <div class="modal-head">
            <span id="modal-title" data-i18n="modal.title.preview">
              预览
            </span>
            <div class="modal-actions">
              <a id="modal-download" class="outline-btn small" download>
                <span class="ic" data-icon="download" data-icon-size="14" />
                <span data-i18n="common.download">下载</span>
              </a>
              <button
                id="modal-close"
                class="icon-ghost"
                data-icon="x"
                data-icon-size="16"
                aria-label="Close"
                data-i18n-aria="common.close"
                type="button"
              />
            </div>
          </div>
          <div id="modal-body" class="modal-body" />
        </div>
      </div>

      <div
        id="proj-modal"
        class="modal hidden"
        role="dialog"
        aria-modal="true"
        aria-labelledby="proj-modal-title"
      >
        <div class="modal-box small-box">
          <div class="modal-head">
            <span id="proj-modal-title" data-i18n="projModal.title">
              New Project
            </span>
            <button
              id="proj-modal-close"
              class="icon-ghost"
              data-icon="x"
              data-icon-size="16"
              aria-label="Close"
              data-i18n-aria="common.close"
              type="button"
            />
          </div>
          <div class="form">
            <label data-i18n="skill.label.name">Name</label>
            <input
              id="pm-name"
              type="text"
              data-i18n-ph="projModal.name.placeholder"
              placeholder="Project name"
            />
            <label for="pm-folder">{projectFilesCopy("folder")}</label>
            <div class="project-folder-actions">
              <input
                id="pm-folder"
                type="text"
                class="project-folder-input"
                placeholder={projectFilesCopy("folderPlaceholder")}
                aria-describedby="pm-folder-help pm-history-help"
              />
              <button id="pm-browse" class="outline-btn" type="button" onClick={() => browseTypedProjectFolder()}>
                {projectFilesCopy("browse")}
              </button>
            </div>
            <p id="pm-folder-help" class="project-folder-note">{projectFilesCopy("folderHelp")}</p>
            <p id="pm-history-help" class="project-folder-note">{projectFilesCopy("historyHelp")}</p>
            <div id="pm-folder-picker" class="project-folder-picker hidden" aria-live="polite" />
            <label data-i18n="skill.label.desc">Description</label>
            <textarea
              id="pm-desc"
              rows={2}
              data-i18n-ph="projModal.desc.placeholder"
              placeholder="Shown in the project list"
            />
            <label for="pm-ctx">{projectInstructionsCopy("label")}</label>
            <textarea
              id="pm-ctx"
              rows={3}
              placeholder={projectInstructionsCopy("placeholder")}
              aria-describedby="pm-ctx-help"
            />
            <p id="pm-ctx-help" class="project-folder-note">{projectInstructionsCopy("note")}</p>
            <p id="pm-error" class="project-folder-error hidden" role="alert" />
            <div class="form-actions">
              <button id="pm-delete" class="outline-btn danger hidden" data-i18n="common.delete" type="button">
                Delete
              </button>
              <span class="form-actions-spacer" />
              <button id="pm-cancel" class="outline-btn" data-i18n="common.cancel" type="button">
                Cancel
              </button>
              <button id="pm-create" class="solid-btn" data-i18n="projModal.create" type="button">
                Create
              </button>
            </div>
          </div>
        </div>
      </div>
    </>
  );
}
