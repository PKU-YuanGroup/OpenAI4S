/** Artifact DTO the Files dock and Viewer share. Port of `_artifact_json` fields. */

export type ArtifactRow = {
  id: string;
  artifact_id?: string;
  filename?: string | null;
  content_type?: string | null;
  size_bytes?: number | null;
  version_id?: string | null;
  latest_version_id?: string | null;
  checksum?: string | null;
  project_id?: string | null;
  root_frame_id?: string | null;
  priority?: number | null;
  created_at?: string | null;
  is_user_upload?: boolean | number | null;
  /** ART-4, decided by the server (`artifact_role`): `process` is how a result was made. */
  role?: "deliverable" | "process" | "internal" | null;
  producing_cell_id?: string | null;
  /**
   * H-23, session listing only: false when the agent deleted the file from
   * the working directory. Such a row is listed last and left out of the
   * session's file area; absent means unknown (treated as present).
   */
  exists?: boolean | null;
  /**
   * H-38, session listing only: how many versions (drafts) the file has, and
   * which of them `version_id` is (1 for the first).
   */
  version_count?: number | null;
  version_number?: number | null;
  /**
   * R1-UIB-11, session listing only: when the current version was saved.
   * `created_at` is when the file was first made.
   */
  version_created_at?: string | null;
  /**
   * H-28, session listing only: the category the server decided from the
   * content (an empty file is "other", a one-page plot PDF an "image");
   * absent where the name decides.
   */
  kind?: Exclude<FilesKind, ""> | null;
  /**
   * H-90, both listings: the PDF's current version has a first-page PNG,
   * served at `/artifacts/versions/{version_id}/page-preview`.
   */
  page_preview?: boolean | null;
  /** H-26, session listing only: an answer cited the file or the user asked for it. */
  cited?: boolean | null;
  /** When true, Viewer/artUrl pin this `version_id` and never fall back to latest. */
  _exactVersion?: boolean;
  [key: string]: unknown;
};

export type ArtifactPatch = {
  id?: unknown;
  artifact_id?: unknown;
  version_id?: unknown;
  latest_version_id?: unknown;
  checksum?: unknown;
  filename?: unknown;
  content_type?: unknown;
  [key: string]: unknown;
};

export type ArtifactVersionRow = {
  version_id: string;
  filename?: string | null;
  ordinal?: number;
  is_latest?: boolean;
  size_bytes?: number | null;
  content_type?: string | null;
  checksum?: string | null;
  producing_cell_id?: string | null;
  created_at?: string | null;
};

export type RendererCatalogItem = {
  renderer_id: string;
  label?: string;
  capabilities?: string[];
  sandboxed?: boolean;
  [key: string]: unknown;
};

export type RendererDescriptor = {
  artifact_id: string;
  version_id?: string;
  matched_by?: string;
  trusted_html?: boolean;
  renderer?: {
    renderer_id?: string;
    label?: string;
    capabilities?: string[];
    sandboxed?: boolean;
    [key: string]: unknown;
  };
  [key: string]: unknown;
};

export type FilesOrigin = "" | "uploaded" | "generated";

/** ART-12 human file categories; the server's `ARTIFACT_KINDS` uses the same table. */
export type FilesKind = "" | "table" | "image" | "report" | "code" | "structure" | "other";

/** ART-12 session-list order. */
export type FilesSort = "newest" | "oldest" | "name";

export type ArtifactIndexPage = {
  artifacts: ArtifactRow[];
  next_cursor: string | null;
  has_more: boolean;
  /** R1-UIB-12: every row the filter matches, across all pages; null when the server did not say. */
  total: number | null;
};

export type ArtifactDeepLink = {
  artifactId: string;
  /** `null` means latest. A provided string must resolve exactly. */
  versionId: string | null;
};

export type VersionResolve =
  | { status: "latest"; artifact: ArtifactRow; versionId: string | null }
  | { status: "exact"; artifact: ArtifactRow; versionId: string }
  | { status: "not-found"; artifactId: string; versionId: string | null }
  | {
      status: "stale";
      artifactId: string;
      versionId: string;
      latestVersionId: string | null;
    };

/** app.js:8414 */
export const TEXT_EXT =
  /\.(md|markdown|txt|text|rst|log|py|ipynb|r|jl|js|ts|sh|bash|zsh|yaml|yml|toml|ini|cfg|conf|env|tex|bib|xml|css|sql|c|cc|cpp|h|hpp|java|go|rs|rb|php|fasta|fa|fastq|nwk|nb)$/i;

/** app.js:8415 */
export const MOL_EXT = /\.(pdb|cif|mmcif|ent|xyz|mol|mol2|sdf|gro)$/i;

/** ART-11: a gzip container by name (its stored type may predate gzip typing). */
export const COMPRESSED_EXT = /\.(gz|gzip|tgz)$/i;

/** ART-11: an Office Open XML workbook. Legacy binary `.xls` is not one. */
export const XLSX_EXT = /\.xlsx$/i;

/** B-06 / M-03 default page size. First screen ≤ 50. */
export const FILES_PAGE_SIZE = 50;
/** B-06 hard cap. */
export const FILES_MAX_PAGE_SIZE = 100;
