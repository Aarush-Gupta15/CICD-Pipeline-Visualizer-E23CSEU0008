# Backend API

Django REST Framework service for the CI/CD Pipeline Visualizer. It imports GitHub Actions data (workflows, runs, jobs, steps) from the GitHub REST API into SQLite and serves it to the dashboard.

## Setup

```bash
cd backend
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env       # optional: add GITHUB_TOKEN
python manage.py migrate
python manage.py runserver 127.0.0.1:8000
```

Import a repository from the dashboard, or from the terminal:

```bash
python manage.py sync_github Aarush-Gupta15/CICD-Pipeline-Visualizer-E23CSEU0008
python manage.py sync_github https://github.com/vitejs/vite
python manage.py sync_github --all
```

`python manage.py seed_demo` creates a fictional, clearly labelled sample repository for offline demos. Syncing a real repository never mixes with sample data: if a sample record has the same name, the import replaces it.

The API uses SQLite by default and stores its database at `backend/db.sqlite3` (override with `DJANGO_DB_PATH`).

## Code layout

- `pipelines/github.py`: a small GitHub REST client built on the standard library. It sends the token only to the API host, never follows redirects to other hosts with it, and turns rate limits into a clear error that includes the reset time.
- `pipelines/sync.py`: maps repositories, workflows, runs, jobs and steps onto the models. It also parses repository input, maps statuses, and extracts log excerpts.
- `pipelines/views.py`: dashboard and run endpoints, plus import, sync and log endpoints.
- `pipelines/tests.py` and `pipelines/tests_github.py`: API tests. GitHub is replaced by a fake client, so the tests run offline.

Endpoints and settings are documented in [../docs/API.md](../docs/API.md).
