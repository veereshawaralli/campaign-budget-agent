# Campaign Budget Agent

A Python agent that uses campaign briefs, signed commercial terms, delivery reports and creative evidence to recommend ad placements and budget allocations. It can analyze completed A/B comparisons and price proposed experiments.

## Run an offline baseline

Use Python 3.14 and place the original, authorized input folder at `dataset/` beside `code/`. The dataset, credentials, model caches, execution traces and submission files are excluded from this source repository.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r code/requirements.txt
.\.venv\Scripts\python.exe code/main.py --split baseline --evaluate
```

The baseline does not call Gemini. Live execution requires separate setup and explicit authorization. See [the implementation guide](code/README.md) for the model configuration, tests and execution modes. The archive replay instructions in that guide require separately generated traces and a manifest.

## Key components

- [Campaign engine](code/campaign/) retrieves as-of evidence and calculates feasible allocations in cents. Semantic and multimodal interpretation can inform the restrictions and creative recommendations.
- [Independent evaluator](code/evaluation/) checks source records, allocation feasibility, citations and comparison validity. A REVIEW verdict requires adjudication.
- [Tests](code/tests/) cover evidence handling, constraints, model integration and recovery.
