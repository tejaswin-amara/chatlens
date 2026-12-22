.PHONY: check lint format typecheck test test-fast security frontend-check

check: lint typecheck test security frontend-check

lint:
	uv run ruff check src tests scripts chatlens-v2/backend
	uv run ruff format --check src tests scripts chatlens-v2/backend
	uv run python scripts/check_adrs.py
	uv run python scripts/harvest_debt.py
	uv run python scripts/lint_migration.py
	uv run python scripts/scan_motion.py
	uv run python scripts/verify_deployment.py --check-config
	! git grep "datetime.now(" src/ | grep -v "src/utils/clock.py"
	! git grep -E "temperature|top_p|top_k" src/parsing/ai_extractor.py

format:
	uv run ruff format src tests scripts chatlens-v2/backend

typecheck:
	uv run mypy src scripts benchmarks chatlens-v2/backend

test:
	uv run pytest -q -W error::RuntimeWarning

test-fast:
	uv run pytest -q -n auto -W error::RuntimeWarning

security:
	uv run python -m pip_audit --local
	uv run python -m detect_secrets scan --baseline .secrets.baseline
	@if command -v gitleaks >/dev/null 2>&1; then gitleaks git --redact --no-banner; fi
	@if command -v osv-scanner >/dev/null 2>&1; then osv-scanner -r .; fi

frontend-check:
	cd chatlens-v2/frontend && npm test -- --run && npm run lint && npx tsc --noEmit && npm run build
