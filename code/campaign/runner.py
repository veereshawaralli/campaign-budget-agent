"""Execution manifest, resumable traces, validated CSV and usage."""
import csv
import hashlib
import json
import os
import platform
from importlib.metadata import version,PackageNotFoundError
from contextlib import contextmanager
from collections import Counter, defaultdict
from pathlib import Path
from .agent import decide
from .provider import Provider
from .billing import entries
from .schema import Plan
from .store import Store, requests

HEADER = list(Plan.model_fields)
CODE = Path(__file__).resolve().parents[1]


def compact(x):
    return json.dumps(x,ensure_ascii=False,separators=(",",":"),allow_nan=False)


def runtime():
    versions = {"python":platform.python_version(),"platform":platform.platform(),"ocr":os.getenv("CAMPAIGN_OCR_VERSION","system")}
    for package in ("av","Pillow","pydantic","winrt-runtime","google-genai","tzdata"):
        try:
            versions[package] = version(package)
        except PackageNotFoundError:
            versions[package] = None
    return versions


def fingerprint(dataset, config, split):
    h = hashlib.sha256(compact([config,split,runtime()]).encode())
    for root in [CODE,dataset]:
        for file in sorted(root.rglob("*")):
            if file.is_file() and (root==dataset or file.suffix in (".py",".txt") and
                                   "traces" not in file.parts and ".venv" not in file.parts):
                h.update(file.relative_to(root).as_posix().encode())
                with file.open("rb") as stream:
                    h.update(hashlib.file_digest(stream,"sha256").digest())
    return h.hexdigest()


def write_atomic(path,content):
    temp = path.with_suffix(path.suffix+".tmp")
    temp.write_text(content,encoding="utf8",newline="\n")
    os.replace(temp,path)


def write_csv(path,plans):
    import io
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf,fieldnames=HEADER,lineterminator="\n")
    writer.writeheader()
    for plan in plans:
        writer.writerow({k:compact(v) if k.endswith("_json") else v for k,v in plan.items()})
    write_atomic(path,buf.getvalue())


def usage_report(path,ledger,config,n):
    events = entries(ledger)
    totals = defaultdict(Counter)
    for event in events:
        totals[event["provider"],event["model"]].update(calls=1,
            input=event.get("input_tokens",0),output=event.get("output_tokens",0),
            cached=event.get("cached_tokens",0),cost=event["cost_usd"] or 0,
            missing=int(event["cost_usd"] is None))
    overall = sum(totals.values(),Counter())
    lines = ["# Run usage", "", f"Completed requests: {n}. Includes billed retries and vision. Local cache hits add no calls.",
             "", "| Provider | Model | Calls | Input | Cached input | Output | Total tokens | Estimated USD | Missing usage |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for (provider,model),v in [*totals.items(),(("Total","all"),overall)]:
        lines.append(f"| {provider} | {model} | {v['calls']} | {v['input']} | {v['cached']} | {v['output']} | "
                     f"{v['input']+v['output']} | {v['cost']:.8f} | {v['missing']} |")
    if n:
        lines.extend(["",f"Per request: {(overall['input']+overall['output'])/n:.3f} tokens, "
                      f"USD {overall['cost']/n:.8f}."])
    lines.extend(["","Assumed USD per million tokens: "+compact(config.get("prices_per_million",{}))])
    write_atomic(path,"\n".join(lines)+"\n")
    return overall


@contextmanager
def run_lock(work):
    work.mkdir(parents=True,exist_ok=True)
    with (work/"run.lock").open("a+b") as lock:
        lock.seek(0)
        if os.name=="nt":
            import msvcrt
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield


def run(root, split, config, work):
    if work.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError("Work directory must be outside dataset")
    with run_lock(work):
        return _run(root,split,config,work)


def _run(root, split, config, work):
    root = Path(root).resolve()
    if work.resolve().is_relative_to(root):
        raise ValueError("Work directory must be outside dataset")
    if config:
        raise ValueError("Legacy model launches disabled. Use gemini_pilot.py for free-tier execution")
    scored = split=="scored"
    if scored and not config:
        raise ValueError("Scored mode requires a configured multimodal provider")
    data = requests(root,not scored)
    if not scored:
        from evaluation.sample import RESERVED
        data = [r for r in data if (r.case_id in RESERVED)==(split=="reserved")]
        if split=="baseline":
            data = data[:1]
    if split=="pilot":
        from pilot import DEVELOPMENT,SYNTHETIC,inputs
        data=[r for r in data if r.case_id in DEVELOPMENT]+[inputs(cid)[0] for cid in SYNTHETIC]
    if len(data)!={"pilot":10,"baseline":1,"development":28,"reserved":9,"scored":500}[split]:
        raise ValueError("Unexpected request coverage")
    with (root/"output.csv").open(encoding="utf8",newline="") as f:
        if next(csv.reader(f))!=HEADER:
            raise ValueError("Unexpected template header")
    stamp = fingerprint(root,config,split)
    run_dir = work/split/stamp
    traces = run_dir/"traces"
    traces.mkdir(parents=True,exist_ok=True)
    ledger = run_dir/"usage.jsonl"
    provider = Provider(config,ledger) if config else None
    if provider:
        provider.observation_dir=run_dir/"observations"
    return execute(root,split,config,run_dir,traces,stamp,ledger,provider,data,scored)


def execute(root,split,config,run_dir,traces,stamp,ledger,provider,data,scored):
    db = Store(root)
    plans = []
    try:
        for req in data:
            file = traces/(req.case_id+".json")
            if file.parent.resolve()!=traces.resolve():
                raise ValueError("Invalid trace ID")
            checksum=file.with_suffix(".sha256")
            if file.exists():
                content=file.read_bytes()
                if not checksum.exists() or checksum.read_text()!=hashlib.sha256(content).hexdigest():
                    raise ValueError("Checkpoint integrity failure")
                tr = json.loads(content)
                if tr["fingerprint"]!=stamp or tr["request"]!=req.model_dump(mode="json"):
                    raise ValueError("Stale trace")
                if tr.get("execution_mode")!=("live" if provider else "offline"):
                    raise ValueError("Checkpoint execution mode mismatch")
                model = Plan.model_validate(tr["plan"])
            else:
                source=db
                if split=="pilot" and req.case_id.startswith("synthetic_"):
                    from pilot import Lab
                    source=Lab(root)
                model,tr = decide(source,req,provider)
                tr["fingerprint"] = stamp
                tr["execution_mode"]="live" if provider else "offline"
                content=compact(tr)+"\n"
                write_atomic(checksum,hashlib.sha256(content.encode()).hexdigest())
                write_atomic(file,content)
            model.validate_budget(req)
            plans.append(tr["plan"])
    finally:
        db.close()
        usage_report(run_dir/"usage_report.md",ledger,config,len(plans))
    target = CODE.parent/"output.csv" if scored else run_dir/"development.csv"
    write_csv(target,plans)
    manifest = dict(split=split, fingerprint=stamp, runtime=runtime(), requests=len(plans),
                    output_sha256=hashlib.sha256(target.read_bytes()).hexdigest(),
                    inference=bool(provider), provider=config.get("provider"),
                    text_model=config.get("text_model"),vision_model=config.get("vision_model"))
    write_atomic(run_dir/"manifest.json",compact(manifest)+"\n")
    return run_dir,target
