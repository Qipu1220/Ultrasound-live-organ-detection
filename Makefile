.PHONY: setup run demo dev test bench proto
# Install dependencies and build the page.
setup:
	cd backend && uv sync
	cd frontend && npm ci && npm run build
# Needs the Clarius Cast SDK: bash tools/setup-cast.sh
run:
	uv run --project backend ultrasound-live
demo:
	uv run --project backend ultrasound-live --demo-source --demo-ai
# Page with hot reload on http://127.0.0.1:5173. Start `make demo` or `make run` in another terminal.
dev:
	cd frontend && npm run dev
test:
	cd backend && uv run ruff check . && uv run ruff format --check . && uv run pytest -q
	cd frontend && npm run build && npm test
# Latency and frame rate with a real Triton: TRITON_URL=host:8001 make bench
bench:
	uv run --project backend python backend/benchmark.py
# Regenerate triton_pb2.py after editing triton.proto.
proto:
	cd backend/ultrasound_live && uv run python -m grpc_tools.protoc -I. --python_out=. triton.proto
