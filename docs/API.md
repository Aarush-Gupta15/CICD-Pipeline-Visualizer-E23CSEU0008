# API Contract

The dashboard reads its data from Django REST Framework. All responses are JSON. Data comes from two sources, which every repository records in its `source` field:

- `github`: imported from the GitHub REST API by the importer below.
- `sample`: fictional records created by `python manage.py seed_demo` for offline demos.

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/health/` | API health check |
| GET | `/api/github/status/` | Whether `GITHUB_TOKEN` is set, plus the remaining GitHub API quota. Also sets the CSRF cookie. |
| GET | `/api/repositories/` | Repositories, most recently synced first, with `workflow_count` and `run_count` |
| POST | `/api/repositories/import/` | Import or refresh any GitHub repository. Body: `{"repository": "owner/name"}`. A github.com URL also works. |
| GET / DELETE | `/api/repositories/<id>/` | One repository. DELETE removes it and its stored runs from the dashboard; nothing changes on GitHub. |
| POST | `/api/repositories/<id>/sync/` | Fetch the latest workflows and runs for an imported repository |
| POST | `/api/repositories/<id>/sync/?quick=1` | Auto-refresh: only the newest runs (`GITHUB_QUICK_SYNC_RUNS`, default 20) and jobs of new or in-progress runs, about 2 GitHub requests |
| GET | `/api/workflows/?repository_id=<id>` | Workflows that are active or have runs, most recently used first |
| GET | `/api/dashboard/?repository_id=<id>&workflow_id=<id>&branch=main&days=7&limit=10` | Metrics, latest run with stages, recent runs, execution trend, branch list, and `data_source` |
| GET | `/api/runs/?workflow_id=<id>&repository_id=<id>&status=failure` | Up to 100 runs; all filters are optional |
| GET | `/api/runs/<id>/` | One run with its stages (GitHub jobs) and their steps. GitHub runs whose jobs are not loaded yet are fetched from GitHub here. A GitHub error is returned as `jobs_error` instead of failing the request. |
| GET | `/api/stages/<id>/log/` | Lines around the first `##[error]` in a GitHub job log (needs `GITHUB_TOKEN`) |

Import and sync return `201` for a new repository and `200` for an existing one, with counts and any `warnings`. Errors return `{"detail": "..."}`:

- `400`: invalid repository, or a sync was requested for sample data.
- `404`: the repository was not found. Private repositories need a token.
- `429`: GitHub's rate limit was reached. The response includes `rate_limit_reset_at`.
- `502` / `503`: the GitHub token was rejected, or GitHub could not be reached.

The endpoints that call GitHub are throttled to `GITHUB_SYNC_THROTTLE` requests per client (default `30/min`).

## How GitHub data maps to the models

| GitHub | Model | Notes |
| --- | --- | --- |
| Repository | `Repository` | `source="github"`, `last_synced_at`, `sync_warning` |
| Workflow (`.github/workflows/*.yml`) | `Workflow` | `state`; `is_active` is true when the state is `active` |
| Workflow run | `PipelineRun` | `status` is derived from GitHub's `status` and `conclusion`. `trigger` is push, pull_request, manual (workflow_dispatch), schedule, or other, and `event` keeps the raw GitHub event. |
| Job | `PipelineStage` | Ordered as GitHub returns them. `steps` holds each step's name, status and duration. `failure_message` holds the failed step and failure annotations. |

Run `status` values are `queued`, `running`, `success`, `failure`, `cancelled`, and `skipped`. GitHub's `timed_out` and `startup_failure` count as `failure`. `action_required` (waiting for approval) counts as `queued`.

## Dashboard filters

All dashboard filters are optional:

- `repository_id` limits the dashboard to one repository.
- `workflow_id` selects a workflow. When it is omitted, the dashboard uses the workflow with the most recent run.
- `branch` selects a branch; omit it or use `all` for every branch.
- `days` accepts `7`, `30`, or `all`.
- `limit` sets how many recent runs are returned (1–100, default 10).

Metrics and the trend use the selected workflow, branch, and date range.

## Sync settings (environment variables)

| Variable | Default | Meaning |
| --- | --- | --- |
| `GITHUB_TOKEN` | empty | Optional token. It raises the rate limit from 60 to 5,000 requests per hour and is required for private repositories and job logs. |
| `GITHUB_SYNC_MAX_RUNS` | `100` | Most recent runs imported per sync |
| `GITHUB_SYNC_JOB_RUNS` | `10` | Most recent runs whose jobs are loaded during a sync; older runs load when opened |
| `GITHUB_QUICK_SYNC_RUNS` | `20` | Newest runs checked by the dashboard's auto-refresh |
| `GITHUB_SYNC_MAX_ANNOTATIONS` | `5` | Failure-annotation requests allowed per sync |
| `GITHUB_SYNC_THROTTLE` | `30/min` | Rate limit for the endpoints that call GitHub |
| `GITHUB_API_URL` | `https://api.github.com` | API base URL (for GitHub Enterprise Server or a local mock) |

A first import of a repository costs about 3 + 10 job requests + up to 5 annotation requests. A re-sync costs 3 requests plus one per new or changed run.
