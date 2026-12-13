"""Run from code/ with python -m evaluation.main RUN_DIRECTORY."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from collections import Counter
from .audit import Auditor
from .sample import compare, load_csv

CODE = Path(__file__).resolve().parents[1]


def evaluate(folder,root):
    scored = folder.parent.name=="scored"
    if folder.resolve().is_relative_to(root.resolve()):
        raise ValueError("No reports in dataset")
    file = CODE.parent/"output.csv" if scored else folder/"development.csv"
    wire = file.read_bytes()
    info = json.loads((folder/"manifest.json").read_text(encoding="utf8"))
    if hashlib.sha256(wire).hexdigest()!=info["output_sha256"] or b"\r" in wire:
        raise ValueError("Changed CSV or non-LF line endings")
    if wire.splitlines()[0]!=(root/"output.csv").read_bytes().splitlines()[0]:
        raise ValueError("Column order mismatch")
    with file.open(encoding="utf8",newline="") as stream:
        for row in csv.DictReader(stream):
            for k,v in row.items():
                if k.endswith("_json"):
                    group = json.loads(v)
                    if not isinstance(group,list) or any(not isinstance(x,dict) for x in group):
                        raise ValueError("JSON arrays of objects required")
                    if json.dumps(group,ensure_ascii=False,allow_nan=False,separators=(",",":"))!=v:
                        raise ValueError("Expected compact single-line JSON")
    rows = load_csv(file)
    audit = Auditor(root)
    traces = {f.stem:f for f in (folder/"traces").glob("*.json")}
    if rows.keys()!=traces.keys() or not rows:
        raise ValueError("Trace coverage")
    if scored:
        with (root/"marketing_requests.csv").open(encoding="utf-8-sig") as file:
            if set(rows)!={v["case_id"] for v in csv.DictReader(file)}:
                raise ValueError("Scored ID coverage")
    gold = {} if scored else load_csv(root/"sample_output.csv",rows.keys())
    results = []
    for cid,p in rows.items():
        tr = json.loads(traces[cid].read_text(encoding="utf8"))
        if tr["fingerprint"]!=folder.name:
            raise ValueError("Run mismatch")
        judge=audit
        if folder.parent.name=="pilot" and cid.startswith("synthetic_"):
            from pilot import inputs
            request,source=inputs(cid)
            judge=Auditor.__new__(Auditor)
            judge.root=root
            judge.records=source
            judge.rows={cid:{k:str(v) if v is not None else "" for k,v in request.model_dump(mode="json").items()}}
            judge.briefs={source["brief"]}
        result = judge.check(tr,p)
        if cid in gold:
            result["sample"] = compare(p,gold[cid])
        results.append(result)
    stats = Counter(v["verdict"] for v in results)
    lines = ["# Independent evaluation","",f"Run {folder.name}","",str(dict(stats)),""]
    if gold:
        samples=[v["sample"] for v in results if "sample" in v]
        for name in samples[0]:
            lines.append(f"- {name} {sum(v[name] for v in samples)}/{len(samples)}")
        lines.extend(["","Structure and numeric agreement do not establish semantic correctness."])
    print("\n".join(lines))
    for v in results:
        lines.extend(["",f"## {v['case_id']} · {v['verdict']}","",", ".join(v["steps"]),
                      ""," | ".join(v["errors"]+v["review"]) or "All audited checks cleared."])
        if "sample" in v:
            lines.append("Sample differences: "+", ".join(k for k,b in v["sample"].items() if not b))
    (folder/"evaluation.md").write_text("\n".join(lines)+"\n",encoding="utf8",newline="\n")
    (folder/"verdicts.json").write_text(json.dumps(results,indent=2)+"\n",encoding="utf8",newline="\n")
    return results


if __name__=="__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("folder",type=Path)
    cli.add_argument("--dataset",type=Path,default=CODE.parent/"dataset")
    args = cli.parse_args()
    if any(x["verdict"]=="FAIL" for x in evaluate(args.folder,args.dataset)):
        raise SystemExit(1)
