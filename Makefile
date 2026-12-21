# FaceFind developer commands. Run `make help` to list them.
# Backend commands run inside backend/ with uv (it installs Python 3.12 for you).

BACKEND := cd backend &&

.PHONY: help env install models up down reset-db migrate migration dev worker seed create-admin test lint format db-shell docker-build docker-models docker-up docker-down phone openapi

help: ## List the commands
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  make %-12s %s\n", $$1, $$2}'

env: ## Create backend/.env from the example, with a random JWT secret
	@if [ -f backend/.env ]; then echo "backend/.env already exists, leaving it alone"; else \
		sed "s/^JWT_SECRET_KEY=.*/JWT_SECRET_KEY=$$(openssl rand -hex 32)/" backend/.env.example > backend/.env; \
		echo "Created backend/.env"; fi

install: ## Install Python packages, including the face model's (onnxruntime, insightface)
	$(BACKEND) uv sync --extra ml

models: ## Download the face model (InsightFace buffalo_l, ~280 MB, non-commercial license)
	$(BACKEND) uv run python -m scripts.download_models

up: ## Start Postgres, Qdrant, Redis (Valkey) and S3 (SeaweedFS) in Docker
	docker compose up -d --wait

down: ## Stop the services (your data is kept)
	docker compose down

reset-db: ## Delete ALL local data and start the services fresh
	docker compose down -v
	docker compose up -d --wait

migrate: ## Bring the database schema up to date
	$(BACKEND) uv run alembic upgrade head

migration: ## Create a migration from model changes: make migration m="add x to y"
	$(BACKEND) uv run alembic revision --autogenerate -m "$(m)"

dev: up migrate ## Start everything and run the API with auto-reload on http://localhost:8000
	$(BACKEND) uv run uvicorn app.main:app --reload --port 8000

worker: ## Run the background worker (processes photos and Drive imports)
	$(BACKEND) uv run python -m app.worker

seed: migrate ## Create a demo admin and a demo event
	$(BACKEND) uv run python -m scripts.seed

create-admin: migrate ## Create an admin account (asks for email, name and password)
	$(BACKEND) uv run python -m scripts.create_admin

test: ## Run the test suite (needs `make up`)
	$(BACKEND) uv run pytest

lint: ## Check code style and types
	$(BACKEND) uv run ruff check . && uv run ruff format --check . && uv run mypy app

format: ## Fix code style automatically
	$(BACKEND) uv run ruff check --fix . && uv run ruff format .

db-shell: ## Open psql inside the Postgres container
	docker compose exec postgres psql -U facefind -d facefind

openapi: ## Refresh frontend/openapi.json and the frontend's TypeScript API types
	$(BACKEND) uv run python -m scripts.export_openapi > ../frontend/openapi.json
	cd frontend && npm run gen:api

docker-build: ## Build the backend image (arm64 on an ARM Mac, like the server)
	docker compose --profile app build

docker-models: docker-build ## Download the face model into the Docker volume
	docker compose --profile app run --rm --no-deps api python -m scripts.download_models

docker-up: ## Run everything in Docker: services, migrations, API on :8000, worker
	docker compose --profile app up -d --build --wait

# A phone can't open "localhost" (that's the phone itself), so this uses this
# computer's address on your Wi-Fi. The phone must be on the same network.
LAN_IP := $(shell ipconfig getifaddr en0 2>/dev/null || hostname -I 2>/dev/null | cut -d' ' -f1)

phone: ## Try the app on a phone on your Wi-Fi (Docker API + frontend dev server)
	# Photo links point at the frontend dev server, which passes them on to storage,
	# so the phone only needs this one address.
	S3_PUBLIC_ENDPOINT_URL=http://$(LAN_IP):5173 docker compose --profile app up -d --build --wait
	@echo ""
	@echo "  On your phone, open:  http://$(LAN_IP):5173"
	@echo "  Guest links work the same way:  http://$(LAN_IP):5173/e/<share code>"
	@echo ""
	@if curl -s -o /dev/null --max-time 2 http://$(LAN_IP):5173; then \
		echo "  A frontend dev server is already running and reachable: using it."; \
	elif lsof -nP -iTCP:5173 -sTCP:LISTEN >/dev/null 2>&1; then \
		echo "  Port 5173 is taken by a dev server phones can't reach. Stop it, then run make phone again."; exit 1; \
	else \
		cd frontend && npx vite --host; \
	fi

docker-down: ## Stop all containers, including the app
	docker compose --profile app down
