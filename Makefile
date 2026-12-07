# Lumen: one-command demo and tooling. Each target calls scripts/py.mjs, which runs the backend virtualenv's Python
# from backend/, so the same commands work on Windows (Git Bash / MSYS make) and on Unix.
# Without make: `npm run demo`, `npm run demo:fast`, `npm run demo:record` do the same.

.PHONY: help demo demo-fast api web record test bench

help:
	@echo "make demo       reset the database, seed 20k users and run the end-to-end scenario (~7 min)"
	@echo "make demo-fast  run the scenario only, on the data already loaded (~30 s)"
	@echo "make api        start the API on :8000"
	@echo "make web        start the dashboard on :5173"
	@echo "make record     record the browser walkthrough to demo-output/lumen-demo.webm (API and dashboard running)"
	@echo "make test       backend tests; results feed the Architecture screen"
	@echo "make bench      regenerate docs/BENCHMARKS.md"

demo:
	node scripts/py.mjs -m scripts.run_demo

demo-fast:
	node scripts/py.mjs -m scripts.run_demo --skip-seed

api:
	node scripts/py.mjs -m uvicorn app.main:app --port 8000

web:
	cd frontend && npm run dev

record:
	npx playwright test --config=playwright.config.ts

test:
	node scripts/py.mjs -m pytest -q -p no:cacheprovider --junitxml=reports/pytest.xml

bench:
	node scripts/py.mjs -m benchmarks.run_benchmarks
