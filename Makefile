# Every target is one command, also written out in the README, so nothing depends on make.

.PHONY: up down reset logs ps test test-all lint typecheck migrate openapi fe-check ingest ingest-embed ingest-report check-boards bm25 bench-search backup backup-check discover dedup-review eval-profiles label label-demo snapshot pool judge eval eval-final eval-fill eval-reduce cowork-export cowork-batch cowork-import

# Eval commands run the CURRENT backend code, mounted over the image's copy: the image is
# rebuilt rarely, and label files written by newer code (new fields) would fail to load
# in stale code (2026-11-27: cowork-import crashed on input_sha256). MSYS_NO_PATHCONV
# keeps Git Bash on Windows from rewriting the container path.
EVAL_RUN = MSYS_NO_PATHCONV=1 docker compose run --rm --no-deps -v ./backend/app:/app/app
# Tests and checks run the working tree, not the copy baked into the api image: the code
# and its test config are mounted. For tests, the host's hash of what is mounted
# (backend/scripts/tree_hash.sh) is checked inside the container (tests/conftest.py),
# which stops the run (exit 4) if they differ. These targets need a POSIX sh (Git Bash on
# Windows), like the eval targets.
CODE_MOUNTS = -v ./backend/app:/app/app -v ./backend/tests:/app/tests -v ./backend/alembic:/app/alembic -v ./backend/pyproject.toml:/app/pyproject.toml -v ./backend/alembic.ini:/app/alembic.ini
TEST_RUN = MSYS_NO_PATHCONV=1 docker compose run --rm $(CODE_MOUNTS) -e JOBMATCH_TEST_TREE_HASH=$$(sh backend/scripts/tree_hash.sh) api
CHECK_RUN = MSYS_NO_PATHCONV=1 docker compose run --rm --no-deps $(CODE_MOUNTS) -v ./backend/scripts:/app/scripts api

up:        ## Build and start the whole stack
	docker compose up -d --build

down:      ## Stop the stack, keep data
	docker compose down

reset:     ## Stop the stack and delete all data volumes
	docker compose down -v

logs:      ## Follow api and worker logs
	docker compose logs -f api worker

ps:        ## Service status
	docker compose ps -a

test:      ## Fast backend tests, 4 in parallel (skips @slow: real models, ingest runs)
	$(TEST_RUN) pytest -n 4 -m "not slow"

test-all:  ## Every backend test, 4 in parallel, with coverage (what CI runs)
	$(TEST_RUN) pytest -n 4 --cov=app --cov-report=term-missing

lint:      ## Ruff lint and format check
	$(CHECK_RUN) sh -c "ruff check . && ruff format --check ."

typecheck: ## Mypy, strict
	$(CHECK_RUN) mypy app tests scripts

migrate:   ## Apply database migrations
	docker compose run --rm migrate

openapi:   ## Regenerate frontend/openapi.json and the TypeScript API types (from the working tree)
	MSYS_NO_PATHCONV=1 docker compose run --rm --no-deps -T $(CODE_MOUNTS) -v ./backend/scripts:/app/scripts api python -m scripts.export_openapi > frontend/openapi.json && npm --prefix frontend run gen:api

ingest:    ## Fetch every source, normalise, dedup, embed (one run)
	docker compose run --rm ingest python -m app.ingest.cli run

ingest-embed: ## Embed pending jobs only (no fetching), e.g. to resume an interrupted run
	docker compose run --rm ingest python -m app.ingest.cli embed

bm25:      ## Rebuild and publish the BM25 index from the current pool (no fetching)
	docker compose run --rm ingest python -m app.ingest.cli bm25

bench-search: ## Per-stage search latency (sequential) and under concurrency; writes docs/bench/
	docker compose run --rm -e EMBEDDING_THREADS=4 -v ./docs/bench:/out ingest python -m scripts.bench_search --out /out

backup:    ## pg_dump (custom format) of the database into backups/ (gitignored)
	sh ops/backup.sh backup

backup-check: ## Restore the newest backup into a scratch database and compare row counts
	sh ops/backup.sh check

discover:  ## Find and verify more ATS boards: make discover SOURCE=yc|elevation|commoncrawl [ARGS="--ats workable,recruitee --limit 200"]
	MSYS_NO_PATHCONV=1 docker compose run --rm --no-deps -v ./backend/app:/app/app -v ./docs/bench:/out ingest python -m app.ingest.discover $(SOURCE) $(ARGS) --report-dir /out

dedup-review: ## Sample 50 near-duplicate pairs from the live pool for hand review (read-only)
	docker compose run --rm --no-deps -v ./docs/bench:/out ingest python -m scripts.dedup_review --out /out/dedup-review.md

ingest-report: ## Pool report: totals, eligibility for an India-based candidate, rules, failures
	docker compose run --rm --no-deps ingest python -m app.ingest.cli report --country IN

check-boards: ## Check every board token in companies.yaml is live
	docker compose run --rm --no-deps ingest python -m app.ingest.cli check-boards

fe-check:  ## Frontend lint, typecheck and build
	npm --prefix frontend run lint && npm --prefix frontend run typecheck && npm --prefix frontend run build

eval-profiles: ## Validate and list the 25 fictional eval profiles (eval/profiles)
	$(EVAL_RUN) ingest python -m app.eval.cli profiles

label-demo: ## Throwaway sample (random jobs, FAKE judge labels) in eval/labels/demo, then the tool
	$(EVAL_RUN) ingest python -m app.eval.cli demo --set demo
	$(EVAL_RUN) -p 127.0.0.1:8765:8765 ingest python -m app.eval.cli label --set demo --blind 4 --host 0.0.0.0

snapshot:  ## Freeze the eval pool: make snapshot ID=<id> DUMP=backups/<file>.dump
	$(EVAL_RUN) -v ./backups:/backups:ro ingest python -m app.eval.cli snapshot --id $(ID) --dump /$(DUMP) --commit $$(git rev-parse HEAD)

pool:      ## Run every variant on a snapshot and pool 20 pairs per profile: make pool SET=<name> ID=<id>
	$(EVAL_RUN) ingest python -m app.eval.cli pool --set $(SET) --snapshot $(ID)

judge:     ## LLM-judge a label set (resumable): make judge SET=<name> [ARGS="--sample 10"]
	$(EVAL_RUN) ingest python -m app.eval.cli judge --set $(SET) $(ARGS)

eval:      ## Reduced-corpus NDCG@10 regression gate (what CI runs); make eval FULL=1: the full report in eval/reports/
ifeq ($(FULL),1)
	$(EVAL_RUN) ingest python -m app.eval.cli report --set $(or $(SET),eval-2026-11-25) --commit $$(git rev-parse --short HEAD)
else
	$(EVAL_RUN) api python -m app.eval.cli gate
endif

eval-final: ## The final Phase 4 run: verify, export, report, fill eval/report.md, ADR 0003, docs/claims.md; PREVIEW=1 for incomplete labels (writes only eval/private/preview/)
	$(EVAL_RUN) -v ./docs:/docs ingest python -m app.eval.cli final --set $(or $(SET),eval-2026-11-25) --commit $$(git rev-parse --short HEAD) $(if $(PREVIEW),--preview,)

eval-fill: ## Add every variant's unjudged top-10 jobs as pairs (then make judge): make eval-fill SET=<name>
	$(EVAL_RUN) ingest python -m app.eval.cli fill --set $(SET)

eval-reduce: ## Write the committed reduced corpus from the set's snapshot: make eval-reduce SET=<name>
	$(EVAL_RUN) ingest python -m app.eval.cli reduce --set $(SET)

cowork-export: ## Claude Cowork grading sheets in eval/private/cowork/: make cowork-export SET=<name>
	$(EVAL_RUN) ingest python -m app.eval.cli cowork-export --set $(SET)

cowork-batch: ## One named Cowork batch on an input version: make cowork-batch SET=<name> BATCH=batch-07 IDS=labels/<set>/ids.txt
	$(EVAL_RUN) ingest python -m app.eval.cli cowork-batch --set $(SET) --batch $(BATCH) --ids $(IDS)

cowork-import: ## Check and import one filled sheet: make cowork-import SET=<name> FILE=private/cowork/batch-01.xlsx
	$(EVAL_RUN) ingest python -m app.eval.cli cowork-import --set $(SET) --file $(FILE)

label:     ## The labelling tool on a label set: make label SET=<name>; open http://127.0.0.1:8765
	$(EVAL_RUN) -p 127.0.0.1:8765:8765 ingest python -m app.eval.cli label --set $(SET) --host 0.0.0.0
