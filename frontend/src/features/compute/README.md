# frontend/src/features/compute

[中文说明](README_zh.md)

The Compute dock pane beside the Notebook: the kernel monitor (G-72). It reads `GET /api/v1/kernels/monitor` every 5 s while the pane is visible and lists every live Python/R kernel of the sessions this user may read, grouped by project and session: memory and CPU with small sparklines, busy or idle and for how long, Cells run, the last Cell's title and code, and a Growing badge when memory climbs at every recent sample. Each session has a Stop button (`POST /kernels/monitor/stop`, after an in-page confirmation) that stops its Python and R kernels through the session's own stop path; it is disabled for a user who is not the session's owner or an admin. The daemon samples the processes from outside the workers and rate-limits the sampling, so polling cannot turn into a process-table scan per request.

## Files

| File | Responsibility |
| --- | --- |
| [`index.ts`](index.ts) | `mountCompute()` renders the panel into `#dock-compute` once (later shows refresh it); `computeTabLabel()` names the dock tab; `openKernelMonitor()` shows it through the published `setActiveTab` (Settings → Compute's "Kernel monitor" row). The dock tab joins the strip once the pane has been shown, as Files does. |
| [`Summary.tsx`](Summary.tsx) | G-73: the sidebar's `#compute-summary` line: "Compute" with the number of running kernels and their memory (or that none runs), amber when one is growing; a click opens the kernel monitor. It re-reads every 15 s while the page is visible and shares the `kernelMonitor` signal with the pane. |
| [`ComputePanel.tsx`](ComputePanel.tsx) | The panel: machine summary (cores, memory, the data folder's disk), totals, project and session groups, kernel cards with sparklines, the Growing badge, the last Cell, and Stop with its confirmation. |
| [`monitor.ts`](monitor.ts) | The route's answer read defensively (`parseMonitor`), the `kernelMonitor` signal the panel renders from, `groupKernels`, `formatBytes` / `formatIdle` / `sparklinePoints`, and `stopSessionKernels` (one request per session at a time). |
| [`copy.ts`](copy.ts) | `computeT`: the pane's strings in English and Chinese. `computeCount` (H-61) picks the `.one` form for a count of one ("1 kernel", "1 cell"). |
| [`compute.css`](compute.css) | Panel styles on the workbench tokens; every row wraps rather than widening the dock. |
| [`compute.test.tsx`](compute.test.tsx) | The route's answer is read defensively and its totals recomputed; kernels group by project and session; a failed read keeps the last answer and says why; Stop runs once per session and reports a refusal; a kernel card shows memory, CPU, idle time, Cells and the last Cell, badges growing memory and a busy kernel; Stop is disabled for someone who may not; the machine, totals and an empty monitor are named; it opens through `setActiveTab`, and its dock tab joins the strip once shown, with its own pane; the sidebar line counts kernels and memory, turns amber when one grows, and opens the monitor. |
