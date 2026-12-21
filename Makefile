# FaceFind developer commands. Run `make help` to list them.
# Backend commands run inside backend/ with uv (it installs Python 3.12 for you).

BACKEND := cd backend &&

.PHONY: help env install models up down reset-db migrate migration dev worker seed create-admin test lint format db-shell docker-build docker-models docker-up docker-down openapi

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

docker-down: ## Stop all containers, including the app
	docker compose --profile app down
