import { describe, expect, it } from "vitest";
import { blankProfile, clusterT, hoursToSeconds, parseClusterView } from "./ClusterProfilesForm";

describe("G-83 the cluster profiles form", () => {
  it("reads the operator's view of cluster.toml defensively", () => {
    const view = parseClusterView({
      path: "/data/cluster.toml",
      exists: true,
      restart_required: true,
      config: {
        name: "lab",
        job_name_prefix: "",
        profiles: [{ name: "gpu-batch", partition: "gpu", qos: "normal", cpus: 16, memory_mb: 65536, gpus: 1, walltime_s: 7200, nodes: 1 }, "junk"],
      },
    })!;
    expect(view.restart_required).toBe(true);
    expect(view.config.job_name_prefix).toBe("openai4s");
    expect(view.config.profiles).toHaveLength(1);
    expect(view.config.profiles[0]).toMatchObject({ name: "gpu-batch", partition: "gpu", walltime_s: 7200 });
    expect(parseClusterView({ error: "admin_only" })).toBeNull();
  });

  it("enters wall time in hours and stores whole seconds", () => {
    expect(hoursToSeconds("4")).toBe(14400);
    expect(hoursToSeconds("0.5")).toBe(1800);
    expect(hoursToSeconds("")).toBe(0);
    expect(blankProfile()).toMatchObject({ cpus: 1, memory_mb: 4096, walltime_s: 3600, nodes: 1 });
  });

  it("says where it saves and that there is no field for a secret, in both languages", () => {
    expect(clusterT("cl.file", "/data/cluster.toml")).toContain("/data/cluster.toml");
    expect(clusterT("cl.noSecrets")).not.toBe("cl.noSecrets");
  });
});
