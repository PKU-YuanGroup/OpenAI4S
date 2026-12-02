export type NotebookOutputArtifact = {
  filename: string;
  artifact_id: string;
  version_id: string;
  url: string;
};

/**
 * NB-1: the workspace script a run-this-file cell (`exec(open("x.py").read())`,
 * `runpy.run_path`, `%run`, R `source`) ran, recorded as it was just before it
 * ran. Absent or null for every other cell.
 */
export type NotebookInlinedScript = {
  path: string;
  content: string;
  size_bytes?: number;
  truncated?: boolean;
  sha256?: string | null;
};

/** Notebook cell record. Shape matches app.js live/persisted cells. */
export type NotebookCell = {
  producing_cell_id?: string;
  cell_id?: string;
  cell_index?: number | string | null;
  kernel_id?: string;
  language?: string;
  origin?: string | null;
  /** The Cell's title as the server records it (`activity_title`, or the model's description; G-55). */
  title?: string;
  source?: string;
  stdout?: string;
  stderr?: string;
  error?: string;
  status?: string;
  figures?: string[];
  output_artifacts?: NotebookOutputArtifact[];
  _artifactBindingsPending?: boolean;
  files_written?: string[];
  files_read?: string[];
  inlined_script?: NotebookInlinedScript | null;
  /** G-72: the kernel process's peak RSS by the end of this Cell, and its CPU seconds. */
  peak_rss_kb?: number | null;
  cpu_seconds?: number | null;
  complete?: boolean;
  draft?: boolean;
  live?: boolean;
  _draftRevision?: number;
  _seenChunks?: Record<string, boolean>;
  generation_id?: string;
  state_revision?: number | string | null;
  attempt_group_id?: string;
  revision_of?: string | null;
  attempt?: number;
  attempt_count?: number;
  is_latest_attempt?: boolean;
  replay_policy?: string;
  visibility?: string;
  stale?: boolean;
  stale_reasons?: unknown[];
  fork_checkpoint_id?: string;
  environment?: string;
  env?: string;
  _revisions?: NotebookCell[];
  _historicalRevision?: boolean;
};

export type KernelStatus = {
  state?: string;
  alive?: boolean;
  turn_running?: boolean;
  generation?: number | string;
  generation_id?: string;
  python_generation_id?: string;
  env?: {
    name?: string;
    kernel_id?: string;
    python_version?: string;
    pending?: string;
  };
  view_only?: boolean;
  trust_state?: string;
  repl_enabled?: boolean;
  artifact_workbench?: boolean;
  explicit_recovery_required?: boolean;
  /**
   * SCI-35: the R slot's own state. Every field above is the Python slot's,
   * so a session that only ran R read as "not started" while R was live.
   */
  r?: KernelSlotStatus;
};

/** One language slot's state, as `kernel_status` reports the R slot. */
export type KernelSlotStatus = {
  state?: string;
  alive?: boolean;
  generation_id?: string | null;
};

export type KernelEnvRow = {
  name: string;
  language?: string;
  runnable?: boolean;
  /** False for an environment discovered on this machine rather than shipped. */
  builtin?: boolean;
  notable?: string[];
  description?: string;
};

export type ScrollBox = {
  scrollHeight: number;
  scrollTop: number;
  clientHeight: number;
  _nbScrollBound?: boolean;
  addEventListener?: (
    type: string,
    listener: () => void,
    opts?: { passive?: boolean },
  ) => void;
};

export type NotebookApi = (
  path: string,
  init?: RequestInit,
) => Promise<Record<string, unknown> | null>;

export type WindowTarget = Record<string, unknown>;
