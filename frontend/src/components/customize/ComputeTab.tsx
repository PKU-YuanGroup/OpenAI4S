import { useEffect, useRef, useState } from "preact/hooks";
import { LANG, t } from "../../i18n";
import { copyLookup } from "../../i18n/copy";
import { api, ApiError, apiErrorText } from "../../features/customize/api";
import { queueRefusalText } from "../../features/chrome/queue-refusal";
import { isTeamMember } from "../../features/chrome/team-identity";
import { closeCust, refreshCustTab } from "../../features/customize/actions";
import { openKernelMonitor } from "../../features/compute";
import { computeT } from "../../features/compute/copy";
import { nestedEditor } from "../../features/customize/state";
import {
  asList,
  asString,
  confirmAction,
  dropEnvSnapshots,
} from "../../features/customize/host";
import { currentId } from "../../stores/session";
import { standardProfileReadiness } from "../../stores/customize";
import { _jobPoll } from "../../stores/ui";
import type { StandardReadiness } from "../../features/customize/environment";
import {
  installOutcome,
  readRuntimes,
  rManagedBuild,
  rPackagesNote,
  runtimeSummary,
  runtimeT,
  type InstallOutcome,
} from "../../features/customize/runtimes";
import { refreshEnvironmentStatus } from "../../features/send/environment";
import { clearLeaseTimeout, scheduleTimeout } from "../../features/customize/timers";
import { useAlive, useTimerLease } from "./use-timer-lease";
import { useTabRead } from "./hooks";
import { markCustomizeLoaded } from "../../features/customize/load";
import { EnvironmentCard } from "../onboarding/ReadinessPanel";
import { ProvisionPanel } from "../onboarding/ProvisionPanel";
import { ot } from "../../features/onboarding/copy";
import { ActionStatus, CustRow, Hdr, InfoRow, type ActionNote } from "./ui";
import { CredentialsLink } from "./CredentialsTab";
import { ProviderCredentials } from "./ProviderCredentials";
import { ClusterProfilesForm } from "./ClusterProfilesForm";
import { LearnMore } from "./NetworkSettings";

/** The read-only check `POST /compute/remote` runs (gateway `_probe_remote_gpu`). */
export function remoteProbeCommand(alias: string): string {
  return `ssh -o ConnectTimeout=8 -o BatchMode=yes ${alias} nvidia-smi --query-gpu=name --format=csv,noheader`;
}

/** Where the compute providers that exist today are described. */
export const COMPUTE_GUIDE_URL = "https://github.com/PKU-YuanGroup/OpenAI4S/blob/main/docs/compute.md";

/** Feature-local: the generated `i18n/en.ts` / `zh.ts` are byte-checked extracts. */
const computeCopy = copyLookup({
  zh: {
    "compute.memberNote":
      "远程算力、安装依赖包和后台作业由本服务器的管理员管理；这里显示的是本机环境的只读信息。",
    // H-55: the daemon's own Python version moved to Diagnostics.
    "compute.hostDetail": "{0} · {1} CPU · {2} GB 内存 · {3} GB 空闲",
    // H-61: until the first read answers, not a row of question marks.
    "compute.reading": "读取中…",
    "compute.hostUnreadable": "无法读取本机的信息。",
    // SCI-18: the generated copy offered "Modal/SSH remote compute" before any
    // Modal provider existed, and nothing hands back a CPU approximation for
    // GPU work. G-81 adds `byoc:modal`, named under "Other remote compute".
    // G-86: one sentence per section; the rest sits behind "Learn more".
    "compute.gpuNone": "本机没有 NVIDIA GPU。",
    "compute.gpuNoneMore":
      "需要 GPU 的技能在本机会失败；内置的结构预测与突变打分在没有远程 GPU 时直接报错，不会用近似结果代替。",
    "compute.gpuNoneSetup": "可在下方添加带 GPU 的 SSH 主机，或使用 NVIDIA NIM。",
    "compute.otherTitle": "其他远程算力",
    "compute.nim": "NVIDIA NIM：智能体可以把作业发到 NVIDIA 托管的 NIM 服务，或本机 GPU 上的 NIM 容器。",
    "compute.nimMore":
      "需要 Docker 和下面的密钥（托管用 NVIDIA_API_KEY，容器用 NGC_API_KEY）；密钥保存在凭据存储里，守护进程环境变量中已设置的优先。",
    // G-81
    "compute.modal": "Modal：智能体可以在你自己的 Modal 账号里用 Modal 沙箱运行作业，可带 GPU，也可不带。",
    "compute.modalMore":
      "需要在守护进程所用的 Python 环境里安装 `modal` 包，并在下面填入 Modal 令牌（ID 和密钥）；令牌保存在凭据存储里，守护进程环境变量中已设置的优先。这个提供方还没有在真实的 Modal 服务上测试过。",
    "compute.slurm": "Slurm 集群：在下面编辑集群配置；用 `openai4s cluster` 命令提交并跟踪批处理作业（submit、list、cancel、logs）。",
    "compute.guide": "算力文档（docs/compute.md）",
    // SCI-19: what Add does before it is clicked.
    "remote.desc": "把 ~/.ssh/config 里的主机用作远程 GPU 算力。",
    "remote.descMore": "在检查之前，OpenAI4S 并不知道哪台主机有 GPU。",
    "remote.addWhat": "「添加」只对主机做一次只读检查：{0}。不会安装任何东西。",
    "remote.addNeeds":
      "主机需要能免密码登录（密钥或 ssh-agent），并有带 nvidia-smi 的 NVIDIA GPU。检查失败的主机仍会列出，标为不可达。",
    "remote.addLater":
      "模型服务要等任务需要时才部署：智能体会在主机上执行可见的 ssh 步骤，每一步都和其他命令一样受你的权限规则约束。主机列表保存在 OpenAI4S 数据目录的 remote_compute.json 中；「移除」只是在这里忘掉该主机，不会改动主机本身。",
    "remote.addedUnreachable":
      "已添加 {0}，但检查没有拿到 GPU 列表（没有应答、需要输入密码，或没有 nvidia-smi）。它会标为不可达；如果它不是 GPU 主机，可以移除。",
    "remote.host": "<主机>",
    // M-27: where a job runs and where its output goes, which nothing said.
    "jobs.desc": "在本机后台运行较长的 bash 命令或 Python 脚本，可查看输出、可取消。",
    "jobs.more":
      "作业以守护进程的用户身份，在 OpenAI4S 数据目录的 compute-jobs 文件夹中运行。作业不属于任何项目或会话：输出（最后 200 KB）只显示在这里，不会存为项目文件，守护进程停止时也会丢失。要让结果随项目保存，请在会话里运行。",
  },
  en: {
    "compute.memberNote":
      "Remote compute, package installs and daemon jobs are managed by this server's administrator. This page shows the local environment, read-only.",
    // H-55: the daemon's own Python version moved to Diagnostics.
    "compute.hostDetail": "{0} · {1} CPU · {2} GB RAM · {3} GB free",
    // H-61: until the first read answers, not a row of question marks.
    "compute.reading": "Reading…",
    "compute.hostUnreadable": "Could not read this machine's details.",
    "compute.gpuNone": "None on this machine.",
    "compute.gpuNoneMore":
      "Skills that need an NVIDIA GPU fail here, and the built-in structure prediction and mutation scoring refuse without a remote GPU rather than return an approximation.",
    "compute.gpuNoneSetup": "Add an SSH host with a GPU below, or use NVIDIA NIM.",
    "compute.otherTitle": "Other remote compute",
    "compute.nim": "NVIDIA NIM: the agent can send jobs to NVIDIA's hosted NIM service or to a NIM container on a local GPU.",
    "compute.nimMore":
      "It needs Docker and a key below (NVIDIA_API_KEY for hosted, NGC_API_KEY for containers); keys are kept in the credential store, and one set in the daemon's environment wins.",
    // G-81
    "compute.modal": "Modal: the agent can run jobs in Modal sandboxes on your own Modal account, with or without a GPU.",
    "compute.modalMore":
      "It needs the `modal` Python package installed in the Python environment the daemon runs, and a Modal token (ID and secret) below; the token is kept in the credential store, and one set in the daemon's environment wins. This provider has not yet been tested against the live Modal service.",
    "compute.slurm":
      "Slurm clusters: edit the cluster profiles below; submit and follow batch jobs with the `openai4s cluster` command (submit, list, cancel, logs).",
    "compute.guide": "Compute guide (docs/compute.md)",
    // SCI-19: what Add does before it is clicked.
    "remote.desc": "Use a host from your ~/.ssh/config as remote GPU compute.",
    "remote.descMore": "OpenAI4S does not know which hosts have a GPU until it checks one.",
    "remote.addWhat": "Add checks the host once, read-only: {0}. Nothing is installed.",
    "remote.addNeeds":
      "The host needs a login that works without a password prompt (a key or ssh-agent) and an NVIDIA GPU with nvidia-smi. A host that fails the check is still listed, marked unreachable.",
    "remote.addLater":
      "Model services are set up later, only when a task needs one: the agent runs visible ssh steps on the host, each going through your permission rules like any other command. The host list is kept in remote_compute.json in the OpenAI4S data directory; Remove forgets a host here and does not change it.",
    "remote.addedUnreachable":
      "Added {0}, but the check got no GPU list (no answer, a password prompt, or no nvidia-smi). It is listed as unreachable; remove it if it is not a GPU host.",
    "remote.host": "<host>",
    // M-27: where a job runs and where its output goes, which nothing said.
    "jobs.desc": "Run a long bash command or Python script in the background on this machine; watch its output and cancel it.",
    "jobs.more":
      "It runs as the daemon's user, in the compute-jobs folder of the OpenAI4S data directory. A job belongs to no project or session: its output (the last 200 KB) is shown here only, is not saved as a project file, and is lost if the daemon stops. To keep results with a project, run the work from a session.",
  },
});

/** Feature-local: the generated `i18n/en.ts` / `zh.ts` are byte-checked extracts. */
const jobsT = copyLookup({
  zh: {
    "jobsRead.loading": "正在读取任务列表…",
    "jobsRead.unavailable": "任务列表暂不可用：{0}",
    "jobsRead.stale": "无法刷新任务列表：{0}",
    "jobsRead.lastConfirmed": "上次确认 {0}",
    "jobsRead.retryIn": "{0} 秒后自动重读。",
    "jobsRead.retry": "重试",
    "jobsRead.checking": "正在读取…",
    "jobsRead.confirmFirst": "状态未确认，重新读取后才能取消。",
    "jobsRead.badReply": "返回的不是任务列表",
  },
  en: {
    "jobsRead.loading": "Loading jobs…",
    "jobsRead.unavailable": "The job list is unavailable: {0}",
    "jobsRead.stale": "Could not refresh the job list: {0}",
    "jobsRead.lastConfirmed": "Last confirmed {0}",
    "jobsRead.retryIn": "Checking again in {0} s.",
    "jobsRead.retry": "Retry",
    "jobsRead.checking": "Checking…",
    "jobsRead.confirmFirst": "Status not confirmed; read it again before cancelling.",
    "jobsRead.badReply": "the reply was not a job list",
  },
});

/**
 * What the job list shows: `loading` before the first answer, `confirmed`
 * once a read succeeded, `stale` when a later read failed (the last
 * confirmed rows stay, stamped), `unavailable` when no read has succeeded.
 */
type JobsRead = {
  phase: "loading" | "confirmed" | "stale" | "unavailable";
  confirmedAt: number | null;
  reason: string;
  /** Seconds until the automatic re-read; 0 when none is scheduled. */
  retryIn: number;
  reading: boolean;
};

/**
 * A failed read while the last confirmed list had a running or queued job is
 * read again after 2 s, then 4 s; the third consecutive failure leaves it to
 * Retry. Only the GET is ever repeated: submit and cancel stay explicit.
 */
const JOB_RETRY_MS = [2000, 4000];

const isActiveJob = (j: Record<string, unknown>) =>
  j.status === "running" || j.status === "queued";

/** The `jobs` array of a reply, or null when the reply is not a job list. */
function jobList(reply: Record<string, unknown>): Record<string, unknown>[] | null {
  const list: unknown = reply.jobs;
  if (!Array.isArray(list)) return null;
  const ok = list.every((j: unknown) => {
    const row = j && typeof j === "object" && !Array.isArray(j) ? (j as Record<string, unknown>) : null;
    return !!row && typeof row.id === "string" && !!row.id && typeof row.status === "string";
  });
  return ok ? (list as Record<string, unknown>[]) : null;
}

/**
 * H-61: the This machine row. `null` is "not read yet": it said "Python ? ·
 * · ? CPU · ? GB RAM · ? GB free" until the read answered.
 */
export function hostLine(host: Record<string, unknown> | null): string {
  if (!host) return computeCopy("compute.reading");
  if (host.unreadable === true) return computeCopy("compute.hostUnreadable");
  const value = (v: unknown) => (v == null || v === "" ? "—" : String(v));
  return computeCopy(
    "compute.hostDetail",
    value(host.machine),
    value(host.cpu_count),
    value(host.ram_gb),
    value(host.disk_free_gb),
  );
}

const pad2 = (n: number) => String(n).padStart(2, "0");
const clock = (at: number | null) => {
  if (at == null) return "";
  const d = new Date(at);
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
};

export function ComputeTab() {
  const alive = useAlive();
  const lease = useTimerLease();
  const [err, setErr] = useState<string | null>(null);
  // `null` until the first read answers (H-61).
  const [gpu, setGpu] = useState<Record<string, unknown> | null>(null);
  const [host, setHost] = useState<Record<string, unknown> | null>(null);
  const [envs, setEnvs] = useState<Record<string, unknown>[]>([]);
  const [remote, setRemote] = useState<Record<string, unknown> | null>(null);
  const [jobs, setJobs] = useState<Record<string, unknown>[]>([]);
  const [jobsRead, setJobsRead] = useState<JobsRead>({
    phase: "loading",
    confirmedAt: null,
    reason: "",
    retryIn: 0,
    reading: false,
  });
  const [pkg, setPkg] = useState("");
  const [installing, setInstalling] = useState(false);
  // The environment listing (`runtimes`: what Python and R resolve to) for the
  // open session, or the defaults when none is open.
  const [listing, setListing] = useState<Record<string, unknown> | null>(null);
  const [listedFor, setListedFor] = useState<string | null>(null);
  const [installed, setInstalled] = useState<InstallOutcome | null>(null);
  const [jobKind, setJobKind] = useState("bash");
  const [jobCmd, setJobCmd] = useState("");
  const [jobBusy, setJobBusy] = useState(false);
  const [alias, setAlias] = useState("");
  const [adding, setAdding] = useState(false);
  // SCI-04: what adding/removing a host and submitting/cancelling a job
  // answered, beside those controls rather than on the session status line.
  const [remoteNote, setRemoteNote] = useState<ActionNote>(null);
  const [jobNote, setJobNote] = useState<ActionNote>(null);
  // Team mode: the SSH host list, remote registration, package installs and
  // daemon jobs are the operator's (403 `admin_only`). A member's tab is the
  // local facts, and it does not ask for what it will be refused.
  const [operatorOnly, setOperatorOnly] = useState(false);
  // One poll chain: each read supersedes the one before it and owns the next
  // tick. Submit and Cancel read too, and every read used to arm a timer of
  // its own, so N chains polled at once and answered out of order.
  // `reading` is the seq of the read in flight (0: none), `failures` the
  // consecutive failed reads, `active` whether the last confirmed list had a
  // running or queued job.
  const jobPoll = useRef<{
    seq: number;
    timer: ReturnType<typeof setTimeout> | 0;
    reading: number;
    failures: number;
    active: boolean;
  }>({ seq: 0, timer: 0, reading: 0, failures: 0, active: false });

  const armJobPoll = (ms: number) => {
    const poll = jobPoll.current;
    poll.timer = scheduleTimeout(
      lease,
      () => {
        poll.timer = 0;
        void loadJobs();
      },
      ms,
    );
    _jobPoll.value = poll.timer;
  };

  // A failed read used to become an empty list and stop the poll: a short
  // 503 looked like every job had gone, and so had their Output buttons.
  const loadJobs = async () => {
    const poll = jobPoll.current;
    const seq = ++poll.seq;
    clearLeaseTimeout(lease, poll.timer);
    poll.timer = 0;
    poll.reading = seq;
    setJobsRead((r) => ({ ...r, retryIn: 0, reading: true }));
    let list: Record<string, unknown>[] | null = null;
    let reason = "";
    try {
      list = jobList(await api("/compute/jobs"));
      if (!list) reason = jobsT("jobsRead.badReply");
    } catch (e) {
      reason = apiErrorText(e);
    }
    if (!alive() || seq !== poll.seq) return;
    poll.reading = 0;
    if (list) {
      poll.failures = 0;
      poll.active = list.some(isActiveJob);
      setJobs(list);
      setJobsRead({ phase: "confirmed", confirmedAt: Date.now(), reason: "", retryIn: 0, reading: false });
      if (poll.active) armJobPoll(1500);
      return;
    }
    poll.failures += 1;
    const delay = poll.active ? JOB_RETRY_MS[poll.failures - 1] || 0 : 0;
    setJobsRead((r) => ({
      phase: r.confirmedAt == null ? "unavailable" : "stale",
      confirmedAt: r.confirmedAt,
      reason,
      retryIn: delay / 1000,
      reading: false,
    }));
    if (delay) armJobPoll(delay);
  };

  /** Retry: a click while a read is in flight joins that read. */
  const retryJobs = () => {
    if (jobPoll.current.reading) return;
    void loadJobs();
  };

  useTabRead(
    "compute",
    async (current) => {
      const session = currentId.value;
      const [g, env, h, list] = await Promise.all([
        api("/compute/gpu").catch(() => ({ available: false })),
        refreshEnvironmentStatus().then(
          (status) => (status as Record<string, unknown> | null) || { environments: [] },
        ),
        api("/compute/local/hostinfo").catch(() => ({ unreadable: true })),
        api(session ? `/frames/${session}/environments` : "/environments").catch(() => null),
      ]);
      if (!current()) return;
      setGpu(g);
      setHost(h);
      setEnvs(asList(env && env.environments) as Record<string, unknown>[]);
      setListing(list);
      setListedFor(session);
      markCustomizeLoaded();
      if (isTeamMember()) return;
      try {
        const info = await api("/compute/remote");
        if (current()) setRemote(info);
      } catch (e) {
        if (e instanceof ApiError && e.status === 403 && e.code === "admin_only") {
          if (current()) setOperatorOnly(true);
          return;
        }
      }
      if (current()) await loadJobs();
    },
    setErr,
  );
  useEffect(
    () => () => {
      _jobPoll.value = null;
    },
    [],
  );

  if (err) return <div>{err}</div>;

  const member = operatorOnly || isTeamMember();
  const readiness = standardProfileReadiness.value as StandardReadiness | null;
  const hosts = remote ? (asList(remote.hosts) as Record<string, unknown>[]) : [];
  const taken = new Set(hosts.map((h) => h.alias));
  const avail = (remote ? asList(remote.available_aliases) : []).filter(
    (a) => !taken.has(a),
  );
  const runtimes = readRuntimes(listing);
  // The daemon's own interpreter is what this tab installs into; discovery
  // lists it as the one built-in environment that is not a conda env.
  const builtinEnv =
    asString(
      (asList(listing && listing.environments) as Record<string, unknown>[]).find(
        (e) => e.builtin === true && e.is_conda === false,
      )?.name,
    ) || "base";

  return (
    <div>
      <Hdr title={t("cust.compute.title")} sub={t("cust.compute.desc")} />
      <CredentialsLink />
      {readiness && readiness.enabled ? (
        <EnvironmentCard
          readiness={readiness}
          canBuild={!member}
          onBuilt={() => refreshCustTab("compute")}
          action={
            <button
              type="button"
              class="outline-btn small"
              onClick={() => refreshCustTab("compute")}
            >
              {t("environment.readiness.refresh")}
            </button>
          }
        />
      ) : null}
      <InfoRow name={t("cust.compute.host")} detail={hostLine(host)} />
      {/* G-72: the live view of what each kernel uses, in the dock. */}
      <CustRow name={computeT("compute.openName")} desc={computeT("compute.openDesc")}>
        <button
          type="button"
          class="outline-btn small"
          data-action="open-kernel-monitor"
          onClick={() => {
            closeCust();
            openKernelMonitor();
          }}
        >
          {computeT("compute.open")}
        </button>
      </CustRow>
      {!gpu ? (
        <InfoRow name="GPU" detail={computeCopy("compute.reading")} />
      ) : gpu.available ? (
        <InfoRow name="GPU" detail={asString(gpu.gpu_name) || t("cust.compute.gpuAvailable")} />
      ) : (
        <CustRow
          name="GPU"
          desc={
            <>
              {computeCopy("compute.gpuNone") +
                (member ? "" : (LANG === "en" ? " " : "") + computeCopy("compute.gpuNoneSetup"))}
              <LearnMore>{computeCopy("compute.gpuNoneMore")}</LearnMore>
            </>
          }
        />
      )}
      {remote ? (
        <>
          <div class="cust-row">
            <div class="info">
              <div class="nm">{t("cust.remote.title")}</div>
              <div class="ds">{computeCopy("remote.desc")}</div>
              <LearnMore>{computeCopy("remote.descMore")}</LearnMore>
            </div>
          </div>
          {hosts.map((h) => (
            <div class="cust-row" key={asString(h.alias)}>
              <div class="info">
                <div class="nm">
                  {(h.reachable ? "🟢 " : "🔴 ") + asString(h.label || h.alias)}
                  <span style={{ opacity: 0.55, fontWeight: 400 }}>
                    {" · " + asString(h.provider)}
                  </span>
                </div>
                <div class="ds">
                  {asString(h.gpus) || (h.reachable ? "" : t("cust.remote.unreachable"))}
                  <br />
                  {asList(h.capabilities).length ? (
                    <>
                      {t("cust.remote.services") + " "}
                      {asList(h.capabilities).map((cp, i) => {
                        const c = cp as Record<string, unknown>;
                        return (
                          <span
                            key={i}
                            style={{
                              display: "inline-block",
                              padding: "1px 7px",
                              margin: "3px 4px 0 0",
                              borderRadius: "8px",
                              background: "rgba(127,127,127,.18)",
                              fontSize: "11px",
                            }}
                          >
                            {asString(c.name) +
                              (c.engine ? " · " + asString(c.engine) : "") +
                              (c.verified ? " ✓" : "")}
                          </span>
                        );
                      })}
                    </>
                  ) : (
                    <span style={{ opacity: 0.6 }}>{t("cust.remote.noservices")}</span>
                  )}
                </div>
              </div>
              <button
                type="button"
                class="outline-btn small"
                onClick={async () => {
                  if (!(await confirmAction(t("cust.remote.confirmRemove", h.alias)))) return;
                  try {
                    await api("/compute/remote/" + encodeURIComponent(asString(h.alias)), {
                      method: "DELETE",
                    });
                    setRemoteNote(null);
                    refreshCustTab("compute");
                  } catch (e) {
                    setRemoteNote({ text: apiErrorText(e), err: true });
                  }
                }}
              >
                {t("common.remove")}
              </button>
            </div>
          ))}
          <div class="cust-row">
            <div class="info">
              <div class="nm">{t("cust.remote.addName")}</div>
              <div class="ds job-submit">
                <select
                  class="cust-input"
                  value={alias}
                  onChange={(e) => setAlias((e.target as HTMLSelectElement).value)}
                >
                  <option value="">
                    {avail.length ? t("cust.remote.pickAlias") : t("cust.remote.noAlias")}
                  </option>
                  {avail.map((a) => (
                    <option value={String(a)} key={String(a)}>
                      {String(a)}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  class="solid-btn small"
                  // SCI-19 / SCI-05: nothing to add until a host is picked.
                  disabled={!alias || adding}
                  onClick={async () => {
                    if (!alias || adding) return;
                    setAdding(true);
                    setRemoteNote(null);
                    try {
                      const r = await api("/compute/remote", {
                        method: "POST",
                        body: JSON.stringify({ alias }),
                      });
                      setRemoteNote({
                        text: r.reachable
                          ? t("cust.remote.added", alias, r.gpus || "")
                          : computeCopy("remote.addedUnreachable", alias),
                        err: !r.reachable,
                      });
                      setAlias("");
                      refreshCustTab("compute");
                    } catch (e) {
                      setRemoteNote({ text: apiErrorText(e), err: true });
                    }
                    setAdding(false);
                  }}
                >
                  {adding ? t("cust.remote.testing") : t("common.add")}
                </button>
              </div>
              <LearnMore>
                <div class="remote-add-what" data-remote-add-what="">
                  <span class="rt-line">
                    {computeCopy(
                      "remote.addWhat",
                      remoteProbeCommand(alias || computeCopy("remote.host")),
                    )}
                  </span>
                  <span class="rt-line">{computeCopy("remote.addNeeds")}</span>
                  <span class="rt-line">{computeCopy("remote.addLater")}</span>
                </div>
              </LearnMore>
              <ActionStatus note={remoteNote} />
            </div>
          </div>
        </>
      ) : null}
      {member ? null : (
        <CustRow
          name={computeCopy("compute.otherTitle")}
          desc={
            <>
              <span class="rt-line">{computeCopy("compute.nim")}</span>
              <LearnMore>{computeCopy("compute.nimMore")}</LearnMore>
              {/* G-82: the NIM keys, saved through the credentials broker. */}
              <ProviderCredentials provider="nvidia" />
              {/* G-81: Modal sandboxes; its token pair through the same broker. */}
              <span class="rt-line">{computeCopy("compute.modal")}</span>
              <LearnMore>{computeCopy("compute.modalMore")}</LearnMore>
              <ProviderCredentials provider="modal" />
              <span class="rt-line">{computeCopy("compute.slurm")}</span>
              {/* G-83: the profiles in cluster.toml, as a form. */}
              <ClusterProfilesForm />
              <a class="rt-line" href={COMPUTE_GUIDE_URL} target="_blank" rel="noopener noreferrer">
                {computeCopy("compute.guide")}
              </a>
            </>
          }
        />
      )}
      {runtimes ? (
        <>
          <InfoRow
            name={runtimeT("rt.title")}
            detail={runtimeT(listedFor ? "rt.desc.session" : "rt.desc.default")}
          />
          <InfoRow name="Python" detail={runtimeSummary("python", runtimes.python)} />
          <CustRow
            name={
              "R" +
              (runtimes.r.available
                ? " · " + runtimeT(runtimes.r.selected ? "rt.r.chosen" : "rt.r.default")
                : "")
            }
            desc={
              <>
                <span class="rt-line">{runtimeSummary("r", runtimes.r)}</span>
                {rPackagesNote(runtimes.r) ? (
                  <span class="rt-line">{rPackagesNote(runtimes.r)}</span>
                ) : null}
                {/* G-25: where R is missing or lacks its key packages, the fix is here. */}
                {rManagedBuild(runtimes.r).build ? (
                  <ProvisionPanel
                    environments={["r"]}
                    repair={rManagedBuild(runtimes.r).repair}
                    canBuild={!member}
                    compact
                    label={ot("onboarding.env.buildR")}
                    onFinished={() => refreshCustTab("compute")}
                  />
                ) : null}
              </>
            }
          />
        </>
      ) : null}
      {envs.map((e) => {
        // H-55: the tracked packages of the environment new sessions run in,
        // read from that environment (versions only when it is the daemon's
        // own). It used to be the daemon's venv, called "built-in".
        const envName = asString(e.environment) || "base";
        const tracked = asList(e.packages) as Record<string, unknown>[];
        const inst = tracked.filter((p) => p.installed);
        const absent = tracked.filter((p) => !p.installed);
        const names = (rows: Record<string, unknown>[], versions: boolean) =>
          rows
            .slice(0, 18)
            .map((p) => asString(p.name) + (versions && p.version ? " " + asString(p.version) : ""))
            .join(", ") + (rows.length > 18 ? " …" : "");
        return (
          <CustRow
            key={asString(e.language)}
            name={
              runtimeT("rt.packages.name", envName) +
              (e.status === "installing" ? " · " + runtimeT("rt.packages.installing") : "")
            }
            desc={
              <>
                {e.python_version ? (
                  <span class="rt-line">{runtimeT("rt.packages.where", asString(e.python_version))}</span>
                ) : null}
                <span class="rt-line">
                  {e.source === "unavailable"
                    ? runtimeT("rt.packages.unavailable", envName)
                    : runtimeT("rt.packages.detail", inst.length, tracked.length, names(inst, true))}
                </span>
                {absent.length ? (
                  <span class="rt-line">
                    {runtimeT("rt.packages.missing", names(absent, false))}
                  </span>
                ) : null}
              </>
            }
          />
        );
      })}
      {member ? (
        <div class="cust-row" data-compute-member-note="">
          <div class="info">
            <div class="ds">{computeCopy("compute.memberNote")}</div>
          </div>
        </div>
      ) : null}
      {member ? null : (
      <>
      <div class="cust-row">
        <div class="info">
          <div class="nm">{t("cust.compute.installExtraName")}</div>
          <div class="ds">
            <input
              class="cust-input"
              placeholder={t("cust.compute.installPlaceholder")}
              value={pkg}
              onInput={(e) => setPkg((e.target as HTMLInputElement).value)}
            />
            <button
              type="button"
              class="outline-btn small"
              // SCI-05: an empty Install or Run did nothing visible; now it cannot be pressed.
              disabled={installing || !pkg.trim()}
              onClick={async () => {
                const pkgs = pkg.trim().split(/\s+/).filter(Boolean);
                if (!pkgs.length) return;
                setInstalling(true);
                setInstalled(null);
                const session = currentId.value;
                try {
                  const r = session
                    ? await api(`/frames/${session}/kernel/install`, {
                        method: "POST",
                        body: JSON.stringify({ packages: pkgs, restart: true }),
                      })
                    : await api(`/kernel/install`, {
                        method: "POST",
                        body: JSON.stringify({ packages: pkgs }),
                      });
                  // Said in the tab and kept there: the toast alone was gone
                  // before the package count below had moved.
                  const outcome = installOutcome(r, {
                    builtinEnv,
                    sessionOpen: !!session,
                    sessionEnv: session === listedFor && runtimes ? runtimes.python.environment : "",
                    fallbackError: t("toast.compute.installSeeLogs"),
                  });
                  if (alive()) setInstalled(outcome);
                  if (r.ok) {
                    dropEnvSnapshots();
                    setPkg("");
                  }
                  refreshCustTab("compute");
                } catch (e) {
                  const message = runtimeT("rt.install.failed", queueRefusalText(e) || apiErrorText(e));
                  if (alive()) setInstalled({ ok: false, lines: [message] });
                }
                setInstalling(false);
              }}
            >
              {installing ? t("cust.compute.installingBtn") : t("cust.compute.installBtn")}
            </button>
            <span class="rt-line">{runtimeT("rt.install.hint", builtinEnv)}</span>
            {installed ? (
              <span class={"rt-line rt-install " + (installed.ok ? "ok" : "err")} role="status">
                {installed.lines.join(" ")}
              </span>
            ) : null}
          </div>
        </div>
      </div>
      <Hdr title={t("cust.jobs.title")} sub={computeCopy("jobs.desc")} />
      <LearnMore>{computeCopy("jobs.more")}</LearnMore>
      <div class="cust-row">
        <div class="info">
          <div class="nm">{t("cust.jobs.submitName")}</div>
          <div class="job-submit">
            <select
              class="cust-input"
              style={{ flex: "0 0 92px" }}
              value={jobKind}
              onChange={(e) => setJobKind((e.target as HTMLSelectElement).value)}
            >
              <option value="bash">bash</option>
              <option value="python">python</option>
            </select>
            <input
              class="cust-input"
              placeholder={t("cust.jobs.cmdPlaceholder")}
              value={jobCmd}
              onInput={(e) => setJobCmd((e.target as HTMLInputElement).value)}
            />
            <button
              type="button"
              class="solid-btn small"
              disabled={jobBusy || !jobCmd.trim()}
              onClick={async () => {
                const command = jobCmd.trim();
                if (!command) return;
                setJobBusy(true);
                setJobNote(null);
                try {
                  await api("/compute/jobs", {
                    method: "POST",
                    body: JSON.stringify({ command, kind: jobKind }),
                  });
                  setJobCmd("");
                  await loadJobs();
                } catch (e) {
                  setJobNote({ text: t("toast.submitFailed", apiErrorText(e)), err: true });
                }
                setJobBusy(false);
              }}
            >
              {t("cust.jobs.runBtn")}
            </button>
          </div>
          <ActionStatus note={jobNote} />
        </div>
      </div>
      <div class="job-list">
        {jobsRead.phase === "stale" || jobsRead.phase === "unavailable" ? (
          <div class="cust-row" role="status">
            <div class="info">
              <div class="nm">
                {jobsT(
                  jobsRead.phase === "stale" ? "jobsRead.stale" : "jobsRead.unavailable",
                  jobsRead.reason,
                )}
              </div>
              <div class="ds">
                {[
                  jobsRead.phase === "stale"
                    ? jobsT("jobsRead.lastConfirmed", clock(jobsRead.confirmedAt))
                    : "",
                  jobsRead.retryIn ? jobsT("jobsRead.retryIn", jobsRead.retryIn) : "",
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </div>
            </div>
            <button
              type="button"
              class="outline-btn small"
              disabled={jobsRead.reading}
              onClick={retryJobs}
            >
              {jobsRead.reading ? jobsT("jobsRead.checking") : jobsT("jobsRead.retry")}
            </button>
          </div>
        ) : null}
        {jobsRead.phase === "loading" ? (
          <div class="dock-empty">{jobsT("jobsRead.loading")}</div>
        ) : jobsRead.phase === "unavailable" ? null : !jobs.length ? (
          <div class="dock-empty">{t("cust.jobs.empty")}</div>
        ) : (
          jobs.map((j) => (
            <div class="cust-row" key={asString(j.id)}>
              <div class="info">
                <div class="nm">
                  <span class={"job-badge " + asString(j.status)}>{asString(j.status)}</span>{" "}
                  <span class="job-cmd">
                    {(asString(j.kind) + "  " + asString(j.command)).slice(0, 80)}
                  </span>
                </div>
                <div class="ds">
                  {(j.duration_s != null ? j.duration_s + "s" : "") +
                    (j.exit_code != null ? " · exit " + j.exit_code : "") +
                    (j.truncated
                      ? " " + t("cust.jobs.dropped", (j.dropped_bytes || 0).toLocaleString())
                      : "")}
                  {jobsRead.phase === "stale" && isActiveJob(j)
                    ? " · " + jobsT("jobsRead.confirmFirst")
                    : ""}
                </div>
              </div>
              <button
                type="button"
                class="outline-btn small"
                onClick={() => {
                  nestedEditor.value = { kind: "job", id: asString(j.id) };
                }}
              >
                {t("cust.jobs.viewOutput")}
              </button>
              {/* Cancel only on a state this read confirmed: a stale row is read again first. */}
              {jobsRead.phase === "confirmed" && isActiveJob(j) ? (
                <button
                  type="button"
                  class="outline-btn small"
                  onClick={async () => {
                    // A failed cancel is a non-2xx now (404 gone, 500 still
                    // running): say so, and re-read either way so the row
                    // shows the job's real state rather than a stale Cancel.
                    setJobNote(null);
                    try {
                      await api(`/compute/jobs/${j.id}/cancel`, { method: "POST" });
                    } catch (e) {
                      setJobNote({ text: t("toast.failed", apiErrorText(e)), err: true });
                    }
                    await loadJobs();
                  }}
                >
                  {t("common.cancel")}
                </button>
              ) : null}
            </div>
          ))
        )}
      </div>
      </>
      )}
    </div>
  );
}
