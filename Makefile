.PHONY: setup init doctor run verify-edge-local

setup:
	python3 -m venv .venv
	. .venv/bin/activate && python -m pip install -e . || true

init:
	./harness init --config config/default.json

doctor:
	./harness validate --config config/default.json --key-file OPENROUTER_API_KEY

run:
	./harness run --config config/default.json --key-file OPENROUTER_API_KEY

verify-edge-local:
	./scripts/verify_edge_local.sh
