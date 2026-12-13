"""Local staging only. No network or submission."""
import argparse
import json
import re
import shutil
import tempfile
from pathlib import Path
from zipfile import ZipFile,ZIP_DEFLATED
from campaign import runner
from production import ROOT,WORK,require,sha,pilot
from reproduce import replay

BASE=runner.CODE.parent
REPORTS=("evaluation.md","usage_report.md","manifest.json","usage.json","verdicts.json")


def archive(path,files):
    with ZipFile(path,"x",compression=ZIP_DEFLATED) as z:
        for name,source in files:
            require(not source.is_symlink() and source.is_file(),"Unexpected staged file")
            z.write(source,name)
    with ZipFile(path) as z:
        require(z.testzip() is None and len(set(z.namelist()))==len(z.namelist()),"Broken archive")


def transcript():
    src=BASE/"agent-trace"/"codex"
    paths=sorted(src.rglob("rollout-*.jsonl"))
    require(paths and (BASE/"log.txt").is_file(),"Stage reviewed closed sessions first")
    for file in paths:
        require(file.resolve().is_relative_to(src.resolve()),"Foreign path")
        data=file.read_text(encoding="utf8")
        require(data.strip() and not re.search(r"AIza[\w-]{32,}|sk-[\w-]{28,}|BEGIN [A-Z ]*PRIVATE KEY|Bearer [\w.-]{18,}",data),
                "Review and redact staged copies")
        for row in data.splitlines():
            require(isinstance(json.loads(row),dict),"Invalid JSONL record")
    inner=BASE/"agent-trace.zip"
    archive(inner,[(p.relative_to(BASE).as_posix(),p) for p in paths])
    archive(BASE/"chat_transcript.zip",[("log.txt",BASE/"log.txt"),(inner.name,inner)])


def build(dry):
    mode="offline-feasibility" if dry else "production-hybrid"
    stamp=runner.fingerprint(ROOT,{} if dry else pilot.read(pilot.CONFIG),mode)
    run=WORK/mode/stamp
    def read(name):
        return json.loads((run/name).read_bytes())
    m=read("manifest.json")
    require(m["mode"]==mode and m["fingerprint"]==stamp and m["verified_csv"] and
            m["inference"]== (not dry) and not read("recovery_queue.json"),"Incomplete run")
    verdicts=read("verdicts.json")
    require(len(verdicts)==500 and len({r["case_id"] for r in verdicts})==500 and
            all(r["verdict"] in ("PASS","REVIEW") for r in verdicts),"Incomplete evaluation")
    require(sha(run/m["file"])==m["output_sha256"],"CSV modified")
    usage=read("usage.json")
    require(usage["mode"]==mode and usage["request_count"]==500 and (dry or usage["attempts"]>0),
            "Missing execution usage")
    if not dry:
        require(not any((BASE/n).exists() for n in ("output.csv","code.zip")),"Move earlier outputs aside")
    with tempfile.TemporaryDirectory(dir=WORK) as temp:
        tmp=Path(temp)
        stage=tmp/"submission-stage"
        stage.mkdir()
        for path in runner.CODE.rglob("*"):
            rel=path.relative_to(runner.CODE)
            if (len(rel.parts)>1 and rel.parts[0] not in ("campaign","evaluation","tests")) or path.is_symlink():
                continue
            if path.is_file() and (path.suffix==".py" or rel.as_posix() in ("README.md","requirements.txt","gemini.free.json")):
                dest=stage/rel
                dest.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(path,dest)
        for name in REPORTS:
            shutil.copyfile(run/name,stage/"evaluation"/name)
        shutil.copytree(run/"traces",stage/"evaluation"/"traces",ignore=shutil.ignore_patterns("*.tmp"))
        zipfile=tmp/"code.zip"
        archive(zipfile,[(p.relative_to(stage).as_posix(),p) for p in stage.rglob("*") if p.is_file()])
        unpacked=tmp/"unpacked"
        with ZipFile(zipfile) as z:
            require({"README.md","requirements.txt","reproduce.py","evaluation/evaluation.md",
                     "evaluation/usage_report.md"}<=set(z.namelist()),"Incomplete archive")
            z.extractall(unpacked)
        replay(ROOT,unpacked/"evaluation"/"traces",tmp/"output.csv",m["output_sha256"],offline=dry)
        if not dry:
            zipfile.rename(BASE/"code.zip")
            (tmp/"output.csv").rename(BASE/"output.csv")
        print("Offline rehearsal only" if dry else "Local archives verified",stamp)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("action",choices=["rehearse","build","transcript"])
    cli.add_argument("--reviewed-closed-sessions",action="store_true")
    args=cli.parse_args()
    if args.action=="transcript":
        require(args.reviewed_closed_sessions,"Inspect closed-session copies first")
        transcript()
    else:
        with runner.run_lock(WORK):
            build(args.action=="rehearse")
