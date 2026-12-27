/** Projects: menu, modal, research view. app.js:6767-6913, 6840-6861. */

import { showNotice } from "../chrome/dialog";
import { publicText } from "../scrub/scrub";
import { actionTimelineCard } from "../timeline/island";
import type { TimelineGroup } from "../timeline/types";
import { t } from "../../i18n";
import {
  _openGen,
  currentId,
  editingProject,
  project,
  projects,
  projectsQuery,
} from "../../stores/session";
import { _modalMode } from "../../stores/ui";
import { API } from "../../base-path";
import { api, apiErrorText } from "./api";
import { binds } from "./binds";
import { hint, reportFailure } from "./chrome";
import { showDashboard, showWorkspace } from "./dashboard";
import { sendDeletion } from "./deletion";
import { $, closeModalEl, el, openModalEl } from "./dom";
import { iconEl } from "./icon";
import { callLane } from "./lane";
import {
  loadProjects,
  loadSessions,
  loadSessionsForScope,
  normalizeProjectQuery,
  sessionListScope,
} from "./load";
import { beginNavigation } from "./navigation";
import { chooseSessionPackage, downloadArtifactBundle } from "./actions";
import { recoverConversation } from "../messages/open";
import { displayProjectName, projectActivityCopy, projectFilesCopy, projectHistoryCopy } from "./copy";
import { browseProjectFolder, openProjectFiles, projectFolderErrorText, resetProjectFolderPicker } from "./project-files";
import { openProjectHistory } from "./project-history";

type ProjectLike = {
  project_id?: string;
  id?: string;
  name?: string;
  description?: string;
  context?: string;
  agent_context?: string;
  folder_path?: string | null;
};

export function projName(id: string | null | undefined): string {
  const p = (projects.value as ProjectLike[]).find((x) => (x.project_id || x.id) === id);
  return p ? displayProjectName(p) || t("proj.fallbackName") : t("proj.fallbackName");
}

export function sanitizeProjectLineage(payload: unknown): {
  project_id: string;
  nodes: Array<Record<string, unknown>>;
  edges: Array<{ from: string; to: string; kind: string }>;
  artifact_count: number;
  version_count: number;
  truncated: boolean;
} {
  const source = payload && typeof payload === "object" ? (payload as Record<string, unknown>) : {};
  const nodes = (Array.isArray(source.nodes) ? source.nodes : [])
    .slice(0, 5000)
    .map((item) => {
      const rec = item && typeof item === "object" ? (item as Record<string, unknown>) : {};
      return {
        id: publicText(rec.id, 160),
        kind: publicText(rec.kind, 48),
        artifact_id: publicText(rec.artifact_id, 120),
        version_id: publicText(rec.version_id, 120),
        filename: publicText(rec.filename, 240),
        root_frame_id: publicText(rec.root_frame_id, 120),
        cell_id: publicText(rec.cell_id || rec.producing_cell_id, 120),
        created_at: rec.created_at,
        latest: !!rec.latest,
      };
    })
    .filter((item) => item.id);
  const ids = new Set(nodes.map((item) => item.id));
  const edges = (Array.isArray(source.edges) ? source.edges : [])
    .slice(0, 10000)
    .map((item) => {
      const rec = item && typeof item === "object" ? (item as Record<string, unknown>) : {};
      return {
        from: publicText(rec.from, 160),
        to: publicText(rec.to, 160),
        kind: publicText(rec.kind, 48),
      };
    })
    .filter((item) => ids.has(item.from) && ids.has(item.to));
  return {
    project_id: publicText(source.project_id, 120),
    nodes,
    edges,
    artifact_count: Number.isFinite(+source.artifact_count!) ? Math.max(0, +source.artifact_count!) : 0,
    version_count: Number.isFinite(+source.version_count!) ? Math.max(0, +source.version_count!) : 0,
    truncated: !!source.truncated,
  };
}

/**
 * M-48: the files of a project lineage payload, one per Artifact: its latest
 * name, how many versions it has, and the cell that made the latest one.
 */
export function projectFiles(
  nodes: ReturnType<typeof sanitizeProjectLineage>["nodes"],
): Array<{ id: string; name: string; versions: number; cell: string }> {
  const files = new Map<string, { id: string; name: string; versions: number; cell: string; latest: boolean }>();
  for (const node of nodes) {
    if (node.kind !== "artifact_version") continue;
    const id = String(node.artifact_id || node.id || "");
    const name = String(node.filename || publicText(node.version_id, 12));
    const cell = String(node.cell_id || "");
    const latest = !!node.latest;
    const file = files.get(id);
    if (!file) {
      files.set(id, { id, name, versions: 1, cell, latest });
      continue;
    }
    file.versions += 1;
    if (latest || !file.latest) {
      file.name = name;
      file.cell = cell || file.cell;
      file.latest = latest;
    }
  }
  return [...files.values()].map(({ id, name, versions, cell }) => ({ id, name, versions, cell }));
}

export async function openProjectResearchView(initialTab = "timeline"): Promise<void> {
  if (!project.value) return;
  const projectId = project.value;
  const mode = "project-research:" + projectId;
  _modalMode.value = mode;
  const title = $("#modal-title");
  if (title) title.textContent = projectActivityCopy("title", projName(projectId));
  const dl = $("#modal-download");
  if (dl) dl.style.display = "none";
  const body = $("#modal-body");
  if (!body) return;
  body.innerHTML = "";
  $("#modal")?.classList.remove("hidden");
  const tabs = el("div", "project-research-tabs");
  const content = el("div", "project-research-content");
  body.appendChild(tabs);
  body.appendChild(content);
  const cache: Record<string, unknown> = { timeline: null, lineage: null };
  const renderTimeline = (data: {
    session_count?: number;
    total_count?: number;
    count?: number;
    groups?: Array<{ session?: { name?: string; root_frame_id?: string } }>;
  }) => {
    content.innerHTML = "";
    const summary = el(
      "div",
      "project-research-summary",
      projectActivityCopy("activitySummary", data.session_count || 0, data.total_count || data.count || 0),
    );
    content.appendChild(summary);
    if (!(data.groups || []).length) {
      content.appendChild(el("div", "dock-empty", t("timeline.empty")));
      return;
    }
    (data.groups || []).forEach((group) => {
      const wrapper = el("div", "project-timeline-entry");
      if (group.session) {
        wrapper.appendChild(
          el(
            "div",
            "project-session-label",
            group.session.name || publicText(group.session.root_frame_id, 12),
          ),
        );
      }
      wrapper.appendChild(actionTimelineCard(group as TimelineGroup));
      content.appendChild(wrapper);
    });
  };
  const renderLineage = (data: ReturnType<typeof sanitizeProjectLineage>) => {
    content.innerHTML = "";
    content.appendChild(
      el(
        "div",
        "project-research-summary",
        projectActivityCopy("filesSummary", data.artifact_count, data.version_count, data.edges.length),
      ),
    );
    const byId = new Map((data.nodes || []).map((item) => [item.id, item]));
    for (const file of projectFiles(data.nodes || [])) {
      const row = el("div", "project-lineage-node");
      row.appendChild(el("span", "project-lineage-name", file.name));
      // One row per file: a file written three times used to be three rows.
      if (file.versions > 1) {
        row.appendChild(el("span", "timeline-pill", projectActivityCopy("versions", file.versions)));
      }
      if (file.cell) row.appendChild(el("span", "project-lineage-cell", publicText(file.cell, 12)));
      content.appendChild(row);
    }
    if (!(data.nodes || []).some((item) => item.kind === "artifact_version")) {
      content.appendChild(el("div", "dock-empty", projectActivityCopy("noFiles")));
    }
    if ((data.edges || []).length) {
      const edges = el("details", "project-lineage-edges");
      edges.appendChild(el("summary", null, projectActivityCopy("links", data.edges.length)));
      data.edges.slice(0, 500).forEach((edge) => {
        const from = byId.get(edge.from);
        const to = byId.get(edge.to);
        edges.appendChild(
          el(
            "div",
            "project-lineage-edge",
            String(
              (from && (from.filename || from.cell_id)) || publicText(edge.from, 12),
            ) +
              " → " +
              String((to && (to.filename || to.cell_id)) || publicText(edge.to, 12)),
          ),
        );
      });
      content.appendChild(edges);
    }
  };
  const select = async (tab: string) => {
    if (_modalMode.value !== mode) return;
    Array.from(tabs.children).forEach((button) => {
      (button as HTMLElement).classList.toggle("active", (button as HTMLElement).dataset.tab === tab);
    });
    content.innerHTML = "";
    content.appendChild(el("div", "dock-empty", t("common.loading")));
    try {
      if (!cache[tab]) {
        if (tab === "timeline") {
          const raw = await api(
            `/projects/${encodeURIComponent(projectId)}/action-timeline?limit=500`,
          );
          cache[tab] = callLane("sanitizeActionTimeline", raw) ?? raw;
        } else {
          cache[tab] = sanitizeProjectLineage(
            await api(`/projects/${encodeURIComponent(projectId)}/lineage?limit=2000`),
          );
        }
      }
      if (_modalMode.value !== mode) return;
      if (tab === "timeline") renderTimeline(cache[tab] as Parameters<typeof renderTimeline>[0]);
      else renderLineage(cache[tab] as ReturnType<typeof sanitizeProjectLineage>);
    } catch (error) {
      if (_modalMode.value === mode) {
        content.innerHTML = "";
        content.appendChild(
          el("div", "timeline-error", publicText((error as Error) && (error as Error).message, 240)),
        );
      }
    }
  };
  (
    [
      ["timeline", projectActivityCopy("activity")],
      ["lineage", projectActivityCopy("files")],
    ] as Array<[string, string]>
  ).forEach(([key, label]) => {
    const button = el("button", "seg-btn", label);
    button.type = "button";
    button.dataset.tab = key;
    button.onclick = () => {
      void select(key);
    };
    tabs.appendChild(button);
  });
  void select(initialTab === "lineage" ? "lineage" : "timeline");
}

export function renderProjMenu(): void {
  const selected = (projects.value as ProjectLike[]).find((p) => (p.project_id || p.id) === project.value);
  const folder = $("#proj-folder-path");
  if (folder) {
    folder.textContent = selected?.folder_path || "";
    folder.title = selected?.folder_path || "";
    folder.classList.toggle("hidden", !selected?.folder_path);
  }
  const current = $("#proj-current");
  if (current) {
    // Code owns this label now (see setTitle): a static repaint must not put
    // the markup's "Project" back over the current project's name.
    current.removeAttribute("data-i18n");
    current.textContent = project.value ? projName(project.value) : t("proj.current.allSessions");
  }
  const m = $("#proj-menu");
  if (!m) return;
  m.innerHTML = "";
  const item = (label: string, iconName: string, onClick: () => void) => {
    const it = el("div", "proj-item");
    it.setAttribute("role", "menuitem");
    const group = el("span");
    group.style.cssText = "display:flex;align-items:center;gap:6px";
    group.appendChild(iconEl(iconName, 16));
    group.appendChild(el("span", null, label));
    it.appendChild(group);
    it.onclick = () => {
      $("#proj-menu")?.classList.add("hidden");
      onClick();
    };
    m.appendChild(it);
    return it;
  };
  if (project.value) {
    const cur = (projects.value as ProjectLike[]).find(
      (p) => (p.project_id || p.id) === project.value,
    );
    if (cur) item(t("proj.menu.settings"), "settings", () => openProjectModal(cur));
    if (cur?.folder_path) item(projectFilesCopy("files"), "files", () => {
      void openProjectFiles(cur.project_id || cur.id || "", cur.name || t("proj.fallbackName"));
    });
    if (cur?.folder_path) item(projectHistoryCopy("menu"), "clock", () => {
      void openProjectHistory(cur.project_id || cur.id || "", cur.name || t("proj.fallbackName"));
    });
    item(projectActivityCopy("menu"), "provenance", () => {
      void openProjectResearchView("timeline");
    });
    item(t("sessionPackage.import"), "cloud-upload", () => {
      try {
        chooseSessionPackage();
      } catch (error) {
        reportFailure(error);
      }
    });
    item(t("proj.menu.downloadArtifacts"), "download", () => {
      try {
        downloadArtifactBundle(
          `${API}/projects/${encodeURIComponent(project.value as string)}/artifacts.zip`,
          `${projName(project.value)}-artifacts.zip`,
        );
      } catch (error) {
        reportFailure(error);
      }
    });
    m.appendChild(el("div", "ctx-sep"));
  }
  item(t("proj.menu.allProjects"), "arrow-left", showDashboard);
  (projects.value as ProjectLike[]).forEach((p) => {
    if ((p.project_id || p.id) !== project.value) {
      item((displayProjectName(p) || t("proj.fallbackName")).slice(0, 26), "box", () => {
        void openProject(p.project_id || p.id || "").catch(reportFailure);
      });
    }
  });
  m.appendChild(el("div", "ctx-sep"));
  item(t("proj.menu.newProject"), "plus", () => openProjectModal());
  m.setAttribute("role", "menu");
}

// The conversation whose project a pending chain of project opens started from;
// a failed open restores it instead of an intermediate choice.
let pendingProjectOrigin: { frameId: string | null; projectId: string | null } | null = null;

/** `replaceUrl`: routing resolves a project address, see `routeInitialView`. */
export async function openProject(id: string, options?: { replaceUrl?: boolean }): Promise<void> {
  // A project trip is navigation: bump the generation so any continuation still
  // parked on an await (an upload-created session about to open its
  // conversation, a resume watchdog) sees a stale token and stands down instead
  // of yanking the view back to where it started.
  // Several quick project choices can supersede each other before any has
  // opened a conversation. Keep the original conversation's project in that
  // chain, rather than treating an intermediate sidebar scope as its owner.
  const previousProject = currentId.value && pendingProjectOrigin?.frameId === currentId.value
    ? pendingProjectOrigin.projectId : project.value;
  const gen = beginNavigation();
  pendingProjectOrigin = { frameId: currentId.value, projectId: previousProject };
  await loadProjects();
  if (_openGen.value !== gen) return;
  project.value = id;
  showWorkspace();
  // Follow a newer read for this same project rather than racing it, and treat
  // a failed or superseded read as "not known yet" instead of "no sessions":
  // creating a conversation on a read that never landed is how an existing
  // project got a stray empty session.
  const result = await loadSessionsForScope(sessionListScope());
  if (_openGen.value !== gen || project.value !== id) return;
  if (result.status !== "loaded") {
    // This navigation already retired the visible frame's history and
    // watchdog reads. A failed directory cannot leave that frame ownerless,
    // and reopening it would rewrite its address with the sidebar's project.
    const retained = currentId.value;
    if (retained) {
      if (_openGen.value !== gen || currentId.value !== retained) return;
      project.value = previousProject;
      pendingProjectOrigin = null;
      renderProjMenu();
      await Promise.allSettled([
        loadSessions(),
        recoverConversation(retained, gen),
        Promise.resolve(callLane("loadArtifacts", retained)),
        Promise.resolve(callLane("loadExecutionLog", retained)),
        Promise.resolve(callLane("loadWorkbenchState", retained)),
      ]);
      // Recovery repaints the composer status. Report the failure after it,
      // or the retained conversation's status clears it before anyone sees it.
      if (_openGen.value === gen && currentId.value === retained) {
        hint(projectFilesCopy("projectOpenFailed", projName(id)), true);
      }
    } else renderProjMenu();
    return;
  }
  renderProjMenu();
  const first = result.rows.find((row) => row.project_id === id);
  // Await the conversation. Fire-and-forget let openProject's callers (routing,
  // dashboard rows, createProject) return before the session existed, so the
  // next navigation raced the open this call had not finished.
  // The child takes its own generation; ownership checks belong before this
  // handoff, not after it.
  if (first?.id) {
    pendingProjectOrigin = null;
    if (options?.replaceUrl) await binds.openConversation(first.id, id, { replaceUrl: true });
    else await binds.openConversation(first.id, id);
  } else {
    const origin = pendingProjectOrigin;
    const retained = currentId.value;
    // Nothing listed: land in the newest session nobody has used, if there
    // is one, instead of creating another empty frame on every visit.
    if (retained) {
      await binds.newSession(id, {
        restoreOnFailure: { frameId: retained, projectId: previousProject },
        reuseEmpty: true,
      });
    } else await binds.newSession(id, { reuseEmpty: true });
    if (pendingProjectOrigin === origin) pendingProjectOrigin = null;
  }
}

export async function createProject(
  name: string,
  description: string,
  context: string,
  folderPath?: string,
): Promise<void> {
  // A navigation that started while the POST was in flight owns the view now;
  // this creation must not yank it to the project it just made.
  const gen = _openGen.value;
  const p = (await api("/projects", {
    method: "POST",
    body: JSON.stringify({ name, description, context, ...(folderPath === undefined ? {} : { folder_path: folderPath.trim() }) }),
  })) as ProjectLike;
  if (_openGen.value !== gen) return;
  await loadProjects();
  if (_openGen.value !== gen) return;
  await openProject(p.project_id || p.id || "");
}

export function closeProjectModal(): void {
  resetProjectFolderPicker();
  closeModalEl($("#proj-modal"));
  editingProject.value = null;
}

// The folder the edited project opened with. A PATCH sends `folder_path` only
// when it changed, so an unrelated edit never revalidates an unavailable folder.
let editingFolderPath = "";

// ONB-6: the folder-field value the open picker was last sent to.
let pickerFollows: string | null = null;

/** Browse: open the folder picker at the path typed in the folder field. */
export function browseTypedProjectFolder(): void {
  pickerFollows = (($("#pm-folder") as HTMLInputElement | null)?.value || "").trim();
  void browseProjectFolder();
}

/**
 * ONB-6: a path typed into the folder field moves an open picker there (a
 * missing folder is said in the picker). Leaving the field moves it only
 * when the path was edited since, so it never undoes the folders clicked
 * through meanwhile; Enter always goes to what is typed.
 */
function followTypedProjectFolder(force: boolean): void {
  const picker = $("#pm-folder-picker");
  const field = $("#pm-folder") as HTMLInputElement | null;
  if (!picker || !field || picker.classList.contains("hidden")) return;
  const typed = field.value.trim();
  if (!typed || (!force && typed === pickerFollows)) return;
  pickerFollows = typed;
  void browseProjectFolder(typed);
}

export function openProjectModal(proj?: ProjectLike | null): void {
  const p = proj || null;
  editingProject.value = p ? p.project_id || p.id : null;
  editingFolderPath = p?.folder_path || "";
  const title = $("#proj-modal .modal-head span");
  if (title) title.textContent = t(p ? "projModal.editTitle" : "projModal.title");
  const name = $("#pm-name") as HTMLInputElement | null;
  const desc = $("#pm-desc") as HTMLTextAreaElement | null;
  const ctx = $("#pm-ctx") as HTMLTextAreaElement | null;
  if (name) {
    name.value = p ? p.name || "" : "";
    // Enter in the name field submits the dialog, as a one-line form does.
    // Not while an IME is composing: that Enter confirms a candidate (229 is
    // what Safari reports for it, with isComposing already false).
    name.onkeydown = (event) => {
      if (event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      void submitProjectModal();
    };
  }
  if (desc) desc.value = p ? p.description || "" : "";
  if (ctx) ctx.value = p ? p.context || p.agent_context || "" : "";
  resetProjectFolderPicker(p?.folder_path || "");
  pickerFollows = null;
  const folder = $("#pm-folder") as HTMLInputElement | null;
  if (folder) {
    folder.onkeydown = (event) => {
      if (event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      followTypedProjectFolder(true);
    };
    folder.onblur = () => followTypedProjectFolder(false);
  }
  showProjectModalError("");
  const create = $("#pm-create");
  if (create) create.textContent = t(p ? "common.save" : "projModal.create");
  $("#pm-delete")?.classList.toggle("hidden", !p);
  openModalEl($("#proj-modal"));
  requestAnimationFrame(() => name?.focus());
}

/**
 * A refused save is shown inside the dialog. It went to the composer hint,
 * which sits under this dialog in a session and is not laid out at all on the
 * dashboard, so Create looked like a button that did nothing.
 */
function showProjectModalError(text: string): void {
  const box = $("#pm-error");
  if (!box) {
    if (text) hint(text, true);
    return;
  }
  box.textContent = text;
  box.classList.toggle("hidden", !text);
  if (!text) return;
  // The form scrolls on a short screen. Its last row is the buttons under the
  // refusal: bring both into view, and the refusal where only one fits.
  const form = box.parentElement;
  if (form) form.scrollTop = form.scrollHeight;
  if (typeof box.scrollIntoView === "function") box.scrollIntoView({ block: "nearest" });
}

export async function submitProjectModal(): Promise<void> {
  const btn = $("#pm-create") as HTMLButtonElement | null;
  const nameEl = $("#pm-name") as HTMLInputElement | null;
  const name = (nameEl?.value || "").trim() || t("palette.action.newProject");
  if (btn) btn.disabled = true;
  showProjectModalError("");
  try {
    if (editingProject.value) {
      const folderPath = ($("#pm-folder") as HTMLInputElement | null)?.value.trim() || "";
      await api(`/projects/${editingProject.value}`, {
        method: "PATCH",
        body: JSON.stringify({
          name,
          description: ($("#pm-desc") as HTMLTextAreaElement | null)?.value,
          context: ($("#pm-ctx") as HTMLTextAreaElement | null)?.value,
          ...(folderPath === editingFolderPath ? {} : { folder_path: folderPath }),
        }),
      });
      // The directory carries the new name to the header and the switcher; a
      // dashboard showing a search reloads the page its box describes too.
      const dashVisible = !$("#dashboard")?.classList.contains("hidden");
      const q = dashVisible ? normalizeProjectQuery(String(projectsQuery.value || "")) : "";
      await Promise.all([loadProjects(), q ? loadProjects({ q }) : null]);
      renderProjMenu();
      if (dashVisible) binds.renderDashProjects();
      closeProjectModal();
    } else {
      await createProject(
        name,
        ($("#pm-desc") as HTMLTextAreaElement | null)?.value || "",
        ($("#pm-ctx") as HTMLTextAreaElement | null)?.value || "",
        ($("#pm-folder") as HTMLInputElement | null)?.value || "",
      );
      closeProjectModal();
    }
  } catch (e) {
    showProjectModalError(t("artifact.save.err", projectFolderErrorText(e)));
  } finally {
    if (btn) btn.disabled = false;
  }
}

/**
 * Before it deletes a linked project, the server saves the local history into
 * the folder once more, and keeps the project when it cannot. Unlinking the
 * folder drops that save. A project with no folder can get the same refusal,
 * while another project's folder does not answer: it has nothing to unlink.
 */
function deletionRefusalText(id: string, error: unknown): string {
  const detail = apiErrorText(error);
  const unsaved = (error as { code?: unknown } | null)?.code === "project_history_save_failed";
  const linked = (projects.value as ProjectLike[]).some((p) => (p.project_id || p.id) === id && p.folder_path);
  return t("toast.deleteFailed", unsaved && linked ? projectFilesCopy("deleteHistoryUnsaved", detail) : detail);
}

/**
 * A refusal is shown inside the dialog, which stays open and covers the status
 * line. Stopping what the project still runs can take seconds, so the button
 * takes no second click meanwhile. The person may also have left the dialog by
 * then (Escape only hides it) or opened it for another project: that one is
 * neither written to nor closed.
 */
export async function deleteProject(id: string): Promise<void> {
  const btn = $("#pm-delete") as HTMLButtonElement | null;
  const shown = () => editingProject.value === id && !$("#proj-modal")?.classList.contains("hidden");
  if (btn) btn.disabled = true;
  showProjectModalError("");
  try {
    if (!(await sendDeletion("/projects/" + id, "project"))) return;
    if (editingProject.value === id) closeProjectModal();
    const gen = _openGen.value;
    await loadProjects();
    if (project.value !== id) renderProjMenu();
    else if (_openGen.value === gen) {
      // Not when a session was opened meanwhile: that is where the person is now.
      project.value = null;
      showDashboard();
    }
  } catch (e) {
    const text = deletionRefusalText(id, e);
    if (shown()) showProjectModalError(text);
    // The status line belongs to a session, and the start page hides it.
    else if ($("#workspace")?.classList.contains("hidden")) void showNotice(text);
    else hint(text, true);
  } finally {
    if (btn) {
      btn.disabled = false;
      // Browsers take the focus off a button that is disabled under it.
      if (shown() && document.activeElement === document.body) btn.focus({ preventScroll: true });
    }
  }
}
