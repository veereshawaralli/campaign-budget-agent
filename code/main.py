import argparse
import json
from pathlib import Path
from campaign.runner import run, CODE


def main():
    cli = argparse.ArgumentParser(description="Campaign agent. Offline sample baseline by default.")
    cli.add_argument("--split",choices=["baseline","development","pilot","reserved","scored"],default="baseline")
    cli.add_argument("--dataset",type=Path,default=CODE.parent/"dataset")
    cli.add_argument("--work",type=Path,default=CODE.parent/".phase-work"/"runs")
    cli.add_argument("--provider-config",type=Path)
    cli.add_argument("--enable-inference",action="store_true")
    cli.add_argument("--authorize-scored-run",action="store_true")
    cli.add_argument("--evaluate",action="store_true",help="Audit the generated rows and traces independently")
    args = cli.parse_args()
    if bool(args.provider_config)!=args.enable_inference:
        cli.error("Both --enable-inference and --provider-config are required for model access.")
    if args.split=="scored" and not args.authorize_scored_run:
        cli.error("Scored output requires --authorize-scored-run.")
    cfg = json.loads(args.provider_config.read_text(encoding="utf8")) if args.provider_config else {}
    run_dir,target = run(args.dataset,args.split,cfg,args.work)
    print("Run",run_dir)
    print("CSV",target)
    if args.evaluate:
        from evaluation.main import evaluate
        verdicts = evaluate(run_dir,args.dataset)
        if any(v["verdict"]=="FAIL" for v in verdicts):
            raise SystemExit(1)


if __name__=="__main__":
    main()
