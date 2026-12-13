"""Read-only replay audit with a separate report. Never promote derived results to checkpoints."""
from pathlib import Path
import json
import gemini_pilot as a
import gemini_stage_b as b
from campaign.addendum import supplement
from evaluation.audit import Auditor
from evaluation.sample import compare,load_csv


def main():
    cfg=a.read(a.CONFIG)
    stamp=a.runner.fingerprint(a.DATA,cfg,"gemini-B-selective")
    folder=a.BASE/"gemini-live/stage-b/pilot"/stamp
    files=sorted((folder/"traces").glob("*.json"))
    if not files:
        raise ValueError("No bound Stage B checkpoints")
    auditor=Auditor(a.DATA)
    targets=load_csv(a.DATA/"sample_output.csv",{f.stem for f in files})
    ledger=a.Ledger.read_only(a.BASE/"quota.sqlite",cfg)
    try:
        results=[]
        for f in files:
            original=b.load_trace(folder,f.stem)
            b.verify(original,ledger)
            derived=supplement(original)
            item=dict(case_id=f.stem,source_sha256=a.digest(f.read_bytes()),new_attempts=0,
                      changes=derived.get("supplement",[]),review_only=derived.get("review_only_candidate"))
            for key,t in (("original",original),("derived",derived)):
                v=auditor.check(t,t["plan"])
                if f.stem in targets:
                    v["sample"]=compare(t["plan"],targets[f.stem])
                item[key]=v
                print(f.stem,key,v["verdict"],sum(v.get("sample",{}).values()),v["errors"])
            item["derived_references"]=derived["plan"]["evidence_refs_json"]
            results.append(item)
        dest=a.BASE/"segment-audit"/"supplements"/stamp
        dest.mkdir(parents=True,exist_ok=True)
        a.runner.write_atomic(dest/"audit.json",json.dumps(results,ensure_ascii=False,indent=2)+"\n")
    finally:
        ledger.close()


if __name__=="__main__":
    main()
