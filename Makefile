.PHONY: setup api web test db up down

setup:            ## Install backend and frontend dependencies
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm install

api:              ## Run the API on :8000 (SQLite unless DATABASE_URL is set)
	cd backend && .venv/bin/uvicorn app.main:app --reload --port 8000

web:              ## Run the operator console on :3000
	cd frontend && npm run dev

test:             ## Run the acceptance scenarios
	cd backend && .venv/bin/python -m pytest -v tests

db:               ## Start only PostgreSQL in Docker (port 5433)
	docker compose up -d db

up:               ## Run everything in Docker: Postgres, API, console
	docker compose up --build

down:
	docker compose down -v
