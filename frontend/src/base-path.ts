/**
 * G-10: serving under a sub-path behind a reverse proxy.
 *
 * With `OPENAI4S_BASE_PATH=/bio` (or `openai4s serve --base-path /bio`) the
 * browser reaches the daemon at `https://host/bio/`. The gateway names that
 * base in every page it serves, as `<meta name="openai4s-base" content="/bio">`
 * (no inline script: the workbench CSP forbids one), and this module is the
 * only place the client turns an app path into the URL the page requests:
 * the API root, the WebSocket, `/static/` files, `/ketcher`, `/preview/`,
 * the sandbox preview path and the session links in the address bar.
 *
 * Unset (the default) there is no meta, `basePath()` is `""` and every
 * function here returns its input unchanged: the root deployment builds
 * exactly the URLs it always did.
 *
 * Links stored in message text (`/api/v1/artifacts/versions/<vid>`) stay
 * root-absolute in storage; the Markdown renderer gives them the base when it
 * draws them, and the code that recognises them strips it again.
 */

/** The `<meta name>` the gateway writes (server/base_path.py). */
export const BASE_META_NAME = "openai4s-base";

/**
 * One or more plain path segments, the same rule the server's `normalize`
 * applies: no empty segment, no `.` or `..`, no percent-encoding, no `?`/`#`.
 */
const PLAIN_SEGMENTS = /^(?:\/[A-Za-z0-9_~-][A-Za-z0-9._~-]*)+$/;

type MetaLike = { getAttribute(name: string): string | null };
type MetaSource = { querySelector(selector: string): MetaLike | null };

/**
 * The base a document names: `""` at the root, else `/a` or `/a/b` with no
 * trailing slash. Anything that is not plain path segments counts as the
 * root, so a malformed meta can never send a request off this origin.
 */
export function readBasePath(doc: MetaSource | null | undefined): string {
  let raw = "";
  try {
    raw = doc?.querySelector(`meta[name="${BASE_META_NAME}"]`)?.getAttribute("content") ?? "";
  } catch {
    return "";
  }
  const value = String(raw).trim().replace(/\/+$/, "");
  return PLAIN_SEGMENTS.test(value) ? value : "";
}

let cached: string | null = null;

/** This page's base path, read once: it cannot change while the page lives. */
export function basePath(): string {
  if (cached === null) cached = readBasePath(typeof document !== "undefined" ? document : null);
  return cached;
}

/** Test seam: pin the base (a string) or forget it so the next read looks again (null). */
export function setBasePathForTests(value: string | null): void {
  cached = value;
}

/**
 * The URL this page requests for an app path: `/api/v1/x` becomes
 * `/bio/api/v1/x` under `/bio`. Only a path-absolute input changes; a full
 * URL, a protocol-relative `//host` (or `/\host`), a `blob:`/`data:` URL, a
 * relative path, `?query` and `#fragment` are returned as given.
 */
export function withBase(path: string, base: string = basePath()): string {
  if (!base || typeof path !== "string" || path.charAt(0) !== "/") return path;
  const second = path.charAt(1);
  if (second === "/" || second === "\\") return path;
  return base + path;
}

/**
 * The app path of an address-bar pathname: `/bio/projects/p/frames/f` is
 * `/projects/p/frames/f`, `/bio` and `/bio/` are `/`. A pathname outside the
 * base (a proxy that already stripped it, or a look-alike such as `/biology`)
 * is returned unchanged.
 */
export function stripBase(pathname: string, base: string = basePath()): string {
  if (!base) return pathname;
  if (pathname === base) return "/";
  if (pathname.startsWith(base + "/")) return pathname.slice(base.length);
  return pathname;
}

/** The versioned API root every same-origin request is built from. */
export const API = withBase("/api/v1");
