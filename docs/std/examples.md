# Examples

Short sketches of each `host` call as a research cell would use it; `host` is already defined in the kernel.

## host.llm

```python
# A str prompt returns a str.
methods = host.read_file("notes/methods.md")["content"]
print(host.llm("Summarise this methods section in two sentences:\n\n" + methods, max_tokens=300, temperature=0.2))
```

```python
# A list fans out in parallel and returns a list of str in the same order.
# Per-request max_tokens / temperature go inside each dict.
abstracts = host.read_file("data/abstracts.txt")["content"].split("\n\n")
labels = host.llm(
    [{"prompt": "Is this abstract about a CRISPR screen? Answer yes or no.\n\n" + a, "max_tokens": 5, "temperature": 0} for a in abstracts],
    max_concurrency=4,
)
print(sum(label.strip().lower().startswith("yes") for label in labels), "of", len(abstracts))
```

## host.judge

```python
claim = "Knockdown of GENE1 reduced colony formation by more than half."
section = host.read_file("notes/results_section.md")["content"]
verdict = host.judge("literature.claim", {"claim": claim, "section": section})
# ok / uncertain / unavailable / disabled are all normal return values.
if verdict["status"] == "ok":
    print(verdict["answers"]["relation"]["value"])  # supports, contradicts or insufficient
else:
    print(verdict["status"], verdict["error_code"])
```

## host.current_model

```python
model = host.current_model()
print("Summaries in this run were drafted by", model)
```

## host.list_models

```python
for m in host.list_models():
    print(m["id"], m["context_window"], m["default"])
```

## host.read_file

```python
head = host.read_file("data/samples.tsv", limit=20)
print(head["total_lines"], "lines; truncated:", head["truncated"])
print(head["content"])
# Read on from a line offset.
rest = host.read_file("data/samples.tsv", offset=20, limit=200)
```

## host.write_file

```python
import json

params = {"min_genes": 200, "max_mito_pct": 15, "n_pcs": 30}
written = host.write_file("config/qc_params.json", json.dumps(params, indent=2))
print(written["path"], written["bytes"])
```

## host.edit_file

```python
# old_string must occur exactly once unless replace_all=True; a miss raises.
host.edit_file("config/qc_params.json", '"max_mito_pct": 15', '"max_mito_pct": 10')
host.edit_file("scripts/align.sh", "--threads 4", "--threads 16", replace_all=True)
```

## host.list_dir

```python
listing = host.list_dir("data")
for entry in listing["entries"]:
    print("dir " if entry["is_dir"] else "file", entry["name"], entry["size_bytes"])
```

## host.glob

```python
reads = host.glob("**/*.fastq.gz", path="data")
print(reads["count"], "FASTQ files")
for rel in reads["matches"]:
    print(rel)
```

## host.grep

```python
hits = host.grep(r"padj\s*<", path="scripts", include="*.R")
for m in hits["matches"]:
    print(f"{m['file']}:{m['line']}: {m['text']}")
```

## host.bash

```python
r = host.bash("samtools flagstat sample1.bam", timeout=300, workdir="data")
print(r["exit_code"])
print(r["stdout"])
```

## host.project_list_dir

```python
for entry in host.project_list_dir("raw")["entries"]:
    print(entry["name"], entry["size_bytes"])
```

## host.project_read_file

```python
sheet = host.project_read_file("raw/sample_sheet.csv", limit=50)
print(sheet["content"])
```

## host.project_glob

```python
found = host.project_glob("**/*.h5ad")
print(found["count"], found["matches"])
```

## host.project_grep

```python
hits = host.project_grep(r"GSE\d+", include="*.md")
for m in hits["matches"]:
    print(m["file"], m["line"], m["text"])
```

## host.project_import_file

```python
import anndata

# Copies the project file into the workspace; the original is left unchanged.
imported = host.project_import_file("raw/pbmc_10k.h5ad")
print(imported["path"], imported["bytes"], imported["sha256"])
adata = anndata.read_h5ad(imported["path"])
```

## host.save_artifact

```python
import pandas as pd

de = pd.read_csv("results/de_genes.csv")
ax = de.plot.scatter(x="log2FoldChange", y="padj", logy=True, s=4)
ax.invert_yaxis()
ax.figure.savefig("volcano.png", dpi=300)
table_vid = host.artifacts(search="de_genes")["artifacts"][0]["latest_version_id"]
saved = host.save_artifact("volcano.png", input_version_ids=[table_vid], description="Volcano plot, treated vs control")
print(saved["version_id"], saved["checksum"])
```

## host.artifacts

```python
listing = host.artifacts()
print(listing["count"], "artifacts in this session")
for a in listing["artifacts"]:
    if a["filename"].endswith(".csv"):
        print(a["filename"], a["size_bytes"], a["latest_version_id"])
# search= ranks the session's artifacts against the words given.
best = host.artifacts(search="normalised counts")["artifacts"][:3]
```

## host.artifact_path

```python
import pandas as pd

vid = host.artifacts(search="de_genes")["artifacts"][0]["latest_version_id"]
de = pd.read_csv(host.artifact_path(vid))
print(de.shape)
```

## host.artifact_marker

```python
saved = host.save_artifact("volcano.png")
marker = host.artifact_marker(saved["version_id"])
print(f"The volcano plot is {marker}.")
```

## host.materialise_artifact

```python
# A version id from another session of the same project, e.g. found with host.query.
source_vid = "<version id from another session>"
copy = host.materialise_artifact(source_vid, filename="clinical_cohort.csv")
print(copy["path"], copy["version_id"], copy["materialised_from_version_id"])
```

## host.view_image

```python
shown = host.view_image(path="volcano.png")
print(shown["model_sees"], shown["note"])
# Look closer at one region: fractions of width and height, [x0, y0, x1, y1].
host.view_image(path="volcano.png", crop=[0.5, 0.0, 1.0, 0.5])
```

## host.submit_output

```python
import pandas as pd

de = pd.read_csv("results/de_genes.csv")
n_sig = int((de["padj"] < 0.05).sum())
host.submit_output(
    {"n_tested": len(de), "n_significant": n_sig, "table": "results/de_genes.csv"},
    [f"Tested {len(de)} genes for differential expression.", f"Found {n_sig} genes at FDR < 0.05.", "Saved the ranked table to results/de_genes.csv."],
    output_schema={"type": "object", "required": ["n_tested", "n_significant"]},
    task_status="completed",
)
```

## host.web_search

```python
found = host.web_search("PoseBusters benchmark protein-ligand docking", num_results=5)
for hit in found["results"]:
    print(hit["title"], hit["url"])
```

## host.web_fetch

```python
# fields= picks values out of a JSON answer by path.
r = host.web_fetch(
    "https://api.crossref.org/works?query=prime+editing&rows=20",
    format="json",
    fields=["message.items[].DOI", "message.items[].title"],
)
print(r["status"], r["fields"])
```

```python
# A long page is cut at max_chars; read on with offset=next_offset.
url = "https://arxiv.org/abs/1706.03762"
page = host.web_fetch(url, max_chars=8000)
text = page["content"]
while page.get("truncated"):
    page = host.web_fetch(url, max_chars=8000, offset=page["next_offset"])
    text += page["content"]
```

## host.web_fetch_many

```python
accessions = ["P04637", "P38398", "P00533"]
pages = host.web_fetch_many([f"https://rest.uniprot.org/uniprotkb/{acc}.fasta" for acc in accessions], format="text")
for page in pages:
    if "error" in page:
        print(page["requested_url"], page["error"])
    else:
        print(page["requested_url"], len(page["content"]), "chars")
```

## host.web_download

```python
dl = host.web_download("https://files.rcsb.org/download/1TUP.cif.gz", "structures/1TUP.cif.gz", max_bytes=50_000_000)
print(dl["path"], dl["bytes"], dl["sha256"])
```

## host.resolve_doi

```python
info = host.resolve_doi("10.1038/s41586-021-03819-2")
print(info["registered"], info["target_host"], info["target_access"])
```

## host.verify_dois

```python
check = host.verify_dois([
    "10.1038/s41586-021-03819-2",
    # A reference dict also compares the cited title / year with the record.
    {"doi": "10.1126/science.abj8754", "title": "Accurate prediction of protein structures and interactions using a three-track neural network", "year": 2021},
])
print(check["note"])
for row in check["results"]:
    print(row["doi"], row["registered"], row["retraction"], row.get("citation"))
```

## host.fetch_fulltext

```python
papers = host.fetch_fulltext(["10.1038/s41586-021-03819-2"], find=["pLDDT", "CASP14"], summary=True)
for row in papers["results"]:
    print(row["doi"], row["text_level"], row["source"])
    print({term: hit["count"] for term, hit in row.get("matches", {}).items()})
```

## host.request_network_access

```python
# The user decides; nothing is widened until they approve.
grant = host.request_network_access("www.ebi.ac.uk", reason="Fetch InterPro domain annotations for the query proteins.")
if grant["granted"]:
    r = host.web_fetch("https://www.ebi.ac.uk/interpro/api/protein/uniprot/P04637", format="json")
```

## host.search_skills

```python
found = host.search_skills("single-cell RNA-seq quality control", limit=3)
# With semantic suggestions on, the rows sit under "results".
hits = found["results"] if isinstance(found, dict) else found
for hit in hits:
    print(hit["name"], hit["score"], hit["description"])
guide = host.load_skill(hits[0]["name"])
print(guide[:3000])
```

## host.load_skill

```python
guide = host.load_skill("figure-style")
print(guide[:3000])  # a slice is that slice of the SKILL.md text
# Helpers in kernel.py are not imported for you; the result names the import line.
print(guide.get("import"))
print(guide.get("helpers"))
```

## host.skill

```python
meta = host.skill("single-cell-rna-analysis")
print(meta["origin"], meta["has_kernel"], meta["read_only"])
print(meta["description"])
```

## host.exec_background

```python
# The code runs in its own fresh kernel: it imports and loads everything itself.
code = """
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.model_selection import cross_val_score
df = pd.read_csv("data/features.csv")
scores = cross_val_score(RandomForestClassifier(n_estimators=500), df.drop(columns="label"), df["label"], cv=5, scoring="roc_auc")
print("mean AUC", scores.mean())
"""
job = host.exec_background(code)
print(job["exec_id"], job["status"])
```

## host.exec_peek

```python
# job came from host.exec_background; peeking never blocks.
snap = host.exec_peek(job["exec_id"])
print(snap["status"], snap["done"])
print(snap["stdout"][-2000:])
```

## host.exec_wait

```python
job = host.exec_background("import time\nfor i in range(3):\n    time.sleep(1)\n    print('epoch', i)")
done = host.exec_wait(job["exec_id"], timeout=1800)
print(done["status"], done["ended_by"], done["duration_s"])
print(done["output_tail"])
```

## host.exec_interrupt

```python
snap = host.exec_peek(job["exec_id"])
if "loss=nan" in snap["stdout"]:
    # One SIGINT to the background cell; the kernel stays alive.
    stopped = host.exec_interrupt(job["exec_id"])
    print(stopped["status"], stopped["interrupted"])
```

## host.exec_list

```python
for run in host.exec_list():
    print(run["exec_id"], run["status"], run["started_at"], run["ended_at"])
```

## host.delegate

```python
# Control-plane (repl) kernel only.
result = host.delegate(
    title="PD-L1 cut-off survey",
    context="We compare PD-L1 IHC scoring in lung adenocarcinoma; background in notes/background.md.",
    task="Find five studies from 2020 on that report a PD-L1 IHC cut-off and their cohort size.",
    output_format="studies: a list of {doi, cutoff, n}; check every DOI with host.verify_dois.",
    constraints=["Do not include preprints."],
    output_schema={"type": "object", "required": ["studies"]},
)
print(result["task_status"])
studies = result["output"]["studies"]
```

## host.collect

```python
# Control-plane (repl) kernel only. wait=False returns handles at once.
handles = host.delegate(
    [{"title": f"QC {s}", "task": f"Run FastQC on data/{s}.fastq.gz and report the per-base quality summary."} for s in ("S1", "S2", "S3")],
    wait=False,
)
# No child_ids: collect every direct child, waiting at most 30 minutes in total.
results = host.collect(timeout=1800)
print(results)  # one row per child
summaries = [r["output"] for r in results if r.get("task_status") == "completed"]
```

```python
# Wait up to ten more minutes, but only for the children that have not finished.
unfinished = [r["child_id"] for r in results if r.get("status") in ("pending", "running")]
# If all of them have finished, the list is empty. An empty list collects
# nothing and returns at once; it does not mean "every child".
print(host.collect(unfinished, timeout=600))
```

## host.children

```python
# Control-plane (repl) kernel only.
for child in host.children():
    print(child["child_id"], child["status"], child["title"])
```

## host.send_message

```python
# Control-plane (repl) kernel only. Steers a running child without restarting it.
running = [c for c in host.children() if c["status"] == "running"]
print(host.send_message(running[0]["child_id"], "Restrict the search to human cohorts; skip mouse studies."))
```

## host.stop_child

```python
# Control-plane (repl) kernel only.
for child in host.children():
    if child["status"] == "running" and child["title"] == "PD-L1 cut-off survey":
        host.stop_child(child["child_id"])
```

## host.delegation_stats

```python
# Control-plane (repl) kernel only.
stats = host.delegation_stats()
print(f"{stats['done']}/{stats['total']} done, {stats['running']} running, {stats['failed']} failed")
```

## host.frames

```python
# Control-plane (repl) kernel only. Browse: root frames of this project.
for f in host.frames(status="done", limit=10)["frames"]:
    print(f["frame_id"], f["name"])
# Search: a regex over frame names and cell code / stdout.
hits = host.frames(pattern=r"DESeq2|edgeR")
# Detail: one frame's cells, oldest first, paged.
if hits["frames"]:
    detail = host.frames(frame_id=hits["frames"][0]["frame_id"])
    for cell in detail["cells"]:
        print(cell["cell_seq"], cell["code"][:80])
```

## host.todo_write

```python
host.todo_write([
    {"id": "qc", "content": "QC and filter cells", "status": "completed", "priority": "high"},
    {"id": "cluster", "content": "Cluster and annotate cell types", "status": "in_progress", "priority": "high"},
    {"id": "de", "content": "Differential expression per cluster", "status": "pending", "priority": "medium"},
])
```

## host.todo_read

```python
todos = host.todo_read()["todos"]
print([t["content"] for t in todos if t["status"] in ("pending", "in_progress")])
```

## host.plan_update

```python
import pandas as pd

host.plan_update("s2", "in_progress")
de = pd.read_csv("results/de_genes.csv")
n_sig = int((de["padj"] < 0.05).sum())
host.plan_update("s2", "completed", result=f"{n_sig} genes at FDR < 0.05; table in results/de_genes.csv")
```

## host.plan_read

```python
plan = host.plan_read()
if plan.get("plan_id"):
    for step in plan["steps"]:
        state = plan["step_status"].get(step["id"], {}).get("status", "pending")
        print(step["id"], state, step["title"])
else:
    print("no approved plan in this session")
```

## host.segment

```python
import pandas as pd

with host.segment("normalisation", objective="CPM-normalise counts and drop low-count genes") as phase:
    counts = pd.read_csv("data/counts.csv", index_col=0)
    cpm = counts / counts.sum() * 1e6
    kept = cpm[(cpm > 1).sum(axis=1) >= 3]
    kept.to_csv("data/cpm_filtered.csv")
    phase.observe({"genes_in": len(counts), "genes_kept": len(kept)})
    phase.set_output("data/cpm_filtered.csv")
# Leaving the block closes the phase: completed, or failed if an exception escaped.
```

## host.begin_segment

```python
# A phase that stays open across cells; keep its id.
phase = host.begin_segment("model selection", objective="Compare three classifiers by 5-fold CV AUC")
segment_id = phase.segment_id
print(segment_id)
```

```python
# A later cell: re-attach, record, then close it explicitly.
phase = host.resume_segment(segment_id)
phase.observe({"model": "random_forest", "cv_auc": float(scores.mean())})
phase.close("completed")
```

## host.resume_segment

```python
# segment_id was printed by host.begin_segment in an earlier cell.
phase = host.resume_segment(segment_id)
phase.set_output({"best_model": best_name, "cv_auc": best_auc})
phase.close("completed")
```

## host.accelerator_status

```python
acc = host.accelerator_status()
for route in acc["candidate_routes"]:
    print(route["execution_target"], route["kind"], route["gpu_count"], route["currently_reachable"])
print(acc["readiness_note"])
```

## host.remote_gpu_status

```python
gpu = host.remote_gpu_status()
if not gpu["configured"]:
    print("no remote GPU host configured")
for h in gpu["hosts"]:
    print(h["alias"], h["gpu_count"], [c["name"] for c in h["capabilities"]])
print("missing:", gpu["missing_core_capabilities"])
```

## host.register_remote_capability

```python
alias = host.remote_gpu_status()["hosts"][0]["alias"]
reg = host.register_remote_capability(
    alias,
    "fold",
    script="/opt/os-fold/fold.sh",
    engine="protenix",
    probe={"kind": "path_exists", "path": "/opt/os-fold/fold.sh"},
)
print(reg["ok"], reg["status"])
```

## host.stage_model_asset

```python
# The source must be an absolute path to a regular file; staging does not admit it.
staged = host.stage_model_asset("/data/checkpoints/esm2_t33_650M_UR50D.pt")
print(staged["path"], staged["sha256"], staged["size"], staged["admitted"])
```

## host.fold

```python
seq = "".join(open("data/target.fasta").read().splitlines()[1:])
pred = host.fold(seq, name="target", gpu=0)
print(pred["engine"], pred["length"], pred["mean_plddt"], pred["ptm"])
print(pred["pdb"], pred["plddt_csv"])
```

## host.score_mutations

```python
seq = "".join(open("data/target.fasta").read().splitlines()[1:])
# positions are 1-based; omit them to score every position.
scan = host.score_mutations(seq, name="target", positions=[12, 13, 61])
print(scan["model"], scan["mean_score"], scan["scores_csv"])
print(scan["top5"])
```

## host.capabilities

```python
caps = host.capabilities()
print(caps["model"], caps["context_window"])
if not caps["network"]:
    print("offline: skip the database search")
if caps["remote_gpu"]["configured"]:
    print([h["alias"] for h in caps["remote_gpu"]["hosts"]])
```

## host.get_user_email

```python
try:
    contact = host.get_user_email()
except RuntimeError:  # no address configured for this install
    contact = None
ua = f"openai4s-analysis (mailto:{contact})" if contact else None
r = host.web_fetch("https://api.crossref.org/works?query=base+editing&rows=5", format="json", user_agent=ua)
```

## host.remember

```python
host.remember("Samples S7 and S9 failed QC in this project and are excluded from every analysis.")
```

## host.review_status

```python
rs = host.review_status()
if rs["enabled"]:
    for review in rs["reviews"]:
        print(review["step_id"], review["verdict"], review["issues_count"], review["summary"])
```

## host.skills

```python
for s in host.skills.list():
    print(s["name"], s["origin"], s["enabled"])
print(host.skills.read("figure-style")[:1000])
```

```python
# Draft a skill, read it back, then publish it to the personal origin.
text = "---\nname: plate-normalise\ndescription: Normalise 96-well plate reads to the blank wells.\n---\n\n1. Subtract the mean of the blank wells from every well.\n"
host.skills.edit("plate-normalise", "SKILL.md", text)
print(host.skills.read("plate-normalise"))
print(host.skills.publish("plate-normalise"))
print(host.skills.status("plate-normalise"))
```

## host.query

```python
# Control-plane (repl) kernel only. Read the session's my_* views.
rows = host.query(
    "SELECT filename, size_bytes, created_at FROM my_artifact_versions WHERE filename LIKE ? ORDER BY created_at DESC",
    params=["%.csv"],
    limit=20,
)
for row in rows:
    print(row["filename"], row["size_bytes"])
# df=True returns a DataFrame when pandas is importable, else {columns, rows}.
edges = host.query("SELECT * FROM my_lineage_edges", df=True)
```

## host.lineage

```python
vid = host.artifacts(search="volcano")["artifacts"][0]["latest_version_id"]
entry = host.lineage[vid]
print(entry.filename, entry.producing_cell_id)
print(entry.code)
graph = host.lineage.graph(vid, direction="up", max_depth=5)
for edge in graph["edges"]:
    print(edge["from"], "->", edge["to"])
```

## host.science

```python
dbs = host.science.list_databases("literature")
print([d["id"] for d in dbs["databases"]])
res = host.science.search("pubmed", "base editing off-target", limit=20, filters={"year_from": 2020})
for rec in res["results"]:
    print(rec["id"], rec["title"])
if res.get("note"):  # what the source left out or could not find
    print(res["note"])
```

```python
import json

# Keep the provenance envelope with the saved data.
with open("pubmed_base_editing.json", "w") as fh:
    json.dump(res["results"], fh)
host.save_artifact("pubmed_base_editing.json", source=res["provenance"], description="PubMed hits, base editing off-target, 2020 on")
more = host.science.search("pubmed", "base editing off-target", limit=20, filters={"year_from": 2020}, cursor=res["next_cursor"])
```

## host.compute

```python
# Control-plane (repl) kernel only.
host.compute.set_concurrency_limit(4)
st = host.compute.status()
print(st["live"], "live jobs; limit", st["limit"])
# Jobs still live when the daemon last stopped: poll them, never resubmit.
for rec in host.compute.reconcile()["recovered"]:
    job = host.compute.create(rec["provider"]).attach_job(rec["job_id"])
    print(rec["job_id"], job.result()["status"])
```

## host.mcp

```python
# Control-plane (repl) kernel only.
connectors = host.mcp.list()
server = connectors[0]["id"]
for tool in host.mcp.tools(server)["tools"]:
    print(tool["name"], "-", tool["description"])
# "search" stands for a tool name listed above; its args follow that tool's inputSchema.
reply = host.mcp.call(server, "search", {"query": "BRCA1 missense variants"})
print(reply["is_error"], reply["text"][:500])
```

## host.endpoints

```python
port = host.endpoints.free_port()
ep = host.endpoints.register("protein-embed", port=port, start=f"python serve_embeddings.py --port {port}", live="/health")
print(ep["url"], ep["status"])
# After the server is up: poll its live route.
print(host.endpoints.probe("protein-embed")["ready"])
print(host.endpoints.status("protein-embed"))
```

## host.credentials

```python
import os

# The vault is in memory for this session only; list() shows names, never values.
host.credentials.set("NCBI_API_KEY", os.environ["NCBI_API_KEY"])
print(host.credentials.list())
api_key = host.credentials.get("NCBI_API_KEY")
```

```python
# A single-use lease: issue it, then redeem it once.
lease = host.credentials.issue("NCBI_API_KEY", purpose="E-utilities query", ttl_seconds=60)
api_key = host.credentials.redeem(lease["token"])["value"]
```

## host.app

```python
import pandas as pd

de = pd.read_csv("results/de_genes.csv")
n_sig = int((de["padj"] < 0.05).sum())
tile = host.app.render("html", f"<h3>Differential expression</h3><p>{n_sig} of {len(de)} genes at FDR &lt; 0.05</p>")
print(tile["tile_id"])
print([t["kind"] for t in host.app.tiles()])
```

## host.env

```python
envs = host.env.list(packages=["biopython", "mdtraj"])
print("current:", envs["current"], "recommended:", envs["recommend"])
for env in envs["environments"]:
    print(env["name"], env["language"], env["missing"])
```

```python
# In its own cell; import the packages in the next one.
host.env.use("struct", reason="Needs Biopython and mdtraj for the trajectory analysis.")
```

## host.Segment

```python
with host.segment("peak calling", metadata={"caller": "MACS3", "qvalue": 0.01}) as seg:
    print(seg.segment_id, seg.episode_id)
    for chrom in ["chr1", "chr2"]:
        seg.observe({"chrom": chrom, "done": True}, kind="progress")
    seg.set_output("peaks/all_peaks.narrowPeak")
```

```python
# A persistent phase is closed by hand, with a status and an optional error.
seg = host.begin_segment("motif enrichment")
try:
    seg.observe("HOMER run started")
except Exception as error:
    seg.close("failed", error=str(error))
else:
    seg.close("completed")
```

## host.ComputeInstance

```python
# Control-plane (repl) kernel only. Leaving the block calls c.close().
with host.compute.create("ssh:hpc") as c:
    gpus = c.call_command("nvidia-smi --query-gpu=name,memory.total --format=csv", intent="list the GPUs on hpc")
    print(gpus["exit_code"], gpus["stdout"])
    c.download("/shared/references/gencode.v44.annotation.gtf.gz", "gencode.v44.annotation.gtf.gz")
```

## host.ComputeJob

```python
# Control-plane (repl) kernel only.
c = host.compute.create("ssh:hpc")
c.upload("run_star.sh", "/scratch/star/run_star.sh")
c.upload("data/samples.tsv", "/scratch/star/samples.tsv")
job = c.submit_job(
    command="bash /scratch/star/run_star.sh /scratch/star/samples.tsv",
    intent="align 24 RNA-seq samples with STAR (32 cores, ~1 h)",
    outputs=["*.bam", "logs/*.txt"],
    idempotency_key="star-align-batch1",
)
print(job)  # the repr is the recovery handle; end the cell here
```

```python
# A later cell: each result() polls once, and harvests when the job is terminal.
res = job.result()
print(job.job_id, job.status, job.workdir)
if job.status in ("succeeded", "failed", "timed_out", "cancelled"):
    print(job.exit_code, res["output_files"])
    c.close()
```

## host.DelegationResults

```python
# Control-plane (repl) kernel only. A list request fans out and returns DelegationResults.
results = host.delegate(
    [f"Summarise the methods of papers/{name}.pdf in five bullet points." for name in ("study_a", "study_b", "study_c")],
    max_turns=8,
)
print(results)  # one compact row per child
for r in results:
    print(r["task_status"], r["output"])
full = results.raw  # a plain list with every field
```

## host.SkillGuidance

```python
guidance = host.load_skill("figure-style")
print(guidance["name"], guidance["version"])
print(guidance[:3000])  # a slice reads the guidance text
print(len(guidance["content"]), "characters in total")
```

## host.LineageEntry

```python
entry = host.lineage[vid]
# Keys read as attributes too.
print(entry.filename, entry.checksum, entry["frame_id"])
print(entry.code)
print(entry.inputs)
```
