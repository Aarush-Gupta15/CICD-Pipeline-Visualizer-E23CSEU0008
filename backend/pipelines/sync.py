"""Import GitHub Actions data (workflows, runs, jobs, steps) into the local database."""

import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Optional

from django.conf import settings
from django.db import transaction
from django.db.models import Count, F, Max, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .github import GitHubClient, GitHubError, GitHubRateLimited
from .models import PipelineRun, PipelineStage, Repository, Workflow

SLUG_PATTERN = re.compile(r"^(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/(?P<name>[A-Za-z0-9._-]{1,100})$")
GITHUB_HOSTS = {"github.com", "www.github.com"}

CONCLUSION_STATUS = {
    "success": "success",
    "neutral": "success",
    "failure": "failure",
    "timed_out": "failure",
    "startup_failure": "failure",
    "cancelled": "cancelled",
    "stale": "cancelled",
    "skipped": "skipped",
    "action_required": "queued",  # waiting for a maintainer to approve the run
}
EVENT_TRIGGER = {
    "push": "push",
    "pull_request": "pull_request",
    "pull_request_target": "pull_request",
    "workflow_dispatch": "manual",
    "schedule": "schedule",
}


# A run's ``updated_at`` is not its end time: GitHub also touches it later (for example when
# the 30-day re-run window closes). Durations therefore come from job timings when available;
# an estimate from ``updated_at`` longer than this is treated as unknown (0) until jobs load.
MAX_ESTIMATED_RUN_SECONDS = 24 * 3600
PRIMARY_WORKFLOW_JOB_RUNS = 5
CI_WORKFLOW_NAME = re.compile(r"\b(ci|cd|tests?|build|pipeline)\b", re.IGNORECASE)


class InvalidRepository(ValueError):
    pass


def parse_repository(value):
    """Accept ``owner/name``, a github.com URL, or a git remote and return ``(owner, name)``."""
    text = (value or "").strip()
    if not text:
        raise InvalidRepository("Enter a repository as owner/name or a github.com URL.")
    if text.startswith("git@github.com:"):
        text = text.split(":", 1)[1]
    elif "://" in text or text.lower().split("/", 1)[0] in GITHUB_HOSTS:
        parsed = urllib.parse.urlparse(text if "://" in text else f"https://{text}")
        if parsed.scheme not in ("http", "https") or parsed.netloc.lower() not in GITHUB_HOSTS:
            raise InvalidRepository("Only github.com repository URLs are supported.")
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) < 2:
            raise InvalidRepository("That URL does not point to a repository (expected github.com/owner/name).")
        text = f"{parts[0]}/{parts[1]}"
    text = text.strip("/")
    first = text.split("/", 1)[0]
    if "." in first and text.count("/") >= 2:
        raise InvalidRepository("Only github.com repositories are supported.")
    if text.endswith(".git"):
        text = text[:-4]
    match = SLUG_PATTERN.match(text)
    if not match or match["name"] in {".", ".."}:
        raise InvalidRepository(f"“{value.strip()[:120]}” is not a valid GitHub repository. Use owner/name, e.g. vitejs/vite.")
    return match["owner"], match["name"]


def map_status(status, conclusion):
    if status != "completed":
        return "running" if status == "in_progress" else "queued"
    if not conclusion:
        return "cancelled"
    return CONCLUSION_STATUS.get(conclusion, "failure")


def _dt(value):
    return parse_datetime(value) if value else None


def _seconds(start, end):
    if not start or not end:
        return 0
    return max(0, int((end - start).total_seconds()))


def _first_line(text, limit=255):
    lines = (text or "").strip().splitlines()
    return lines[0][:limit] if lines else ""


class AnnotationBudget:
    """Caps how many extra annotation requests a sync may spend on failed jobs."""

    def __init__(self, remaining):
        self.remaining = remaining

    def take(self):
        if self.remaining <= 0:
            return False
        self.remaining -= 1
        return True


def workflows_with_stats():
    return (
        Workflow.objects.select_related("repository")
        .annotate(
            run_count=Count("runs"),
            ci_run_count=Count("runs", filter=Q(runs__trigger__in=["push", "pull_request"])),
            last_run_at=Max("runs__created_at"),
        )
        .filter(Q(is_active=True) | Q(run_count__gt=0))
        .order_by(F("last_run_at").desc(nulls_last=True), "name")
    )


def ranked_workflows(queryset):
    """Put the repository's main CI workflow first, so the dashboard opens on it.

    Repositories often have bot workflows (lock threads, Dependabot, stale issues) that run
    more often than CI. Prefer workflows with runs, defined in the repository (not GitHub's
    "dynamic/" ones), named like CI, triggered by pushes or pull requests, then recency.
    """
    def score(workflow):
        stem = workflow.file_name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        name = f"{workflow.name} {stem}".replace("_", " ").replace("-", " ")
        return (
            workflow.run_count > 0,
            not workflow.file_name.startswith("dynamic/"),
            bool(CI_WORKFLOW_NAME.search(name)),
            workflow.ci_run_count > 0,
            workflow.last_run_at.timestamp() if workflow.last_run_at else 0,
        )
    return sorted(queryset, key=score, reverse=True)


@dataclass
class SyncResult:
    repository: Repository
    created: bool
    workflows: int = 0
    runs: int = 0
    runs_with_jobs: int = 0
    warnings: list = field(default_factory=list)
    requests_made: int = 0
    rate_limit: Optional[dict] = None


def sync_repository(owner, name, client=None):
    """Fetch a repository's workflows and recent runs from GitHub and store them.

    All repository/workflow/run requests happen before anything is written, so a failure
    (rate limit, 404, network) leaves the database untouched. Job details are then fetched
    for the most recent runs; if that part hits a limit, the sync still succeeds with a warning.
    """
    client = client or GitHubClient()
    repo_data = client.get_repository(owner, name)
    owner, name = repo_data["owner"]["login"], repo_data["name"]
    workflows_data = client.list_workflows(owner, name)
    runs_data = client.list_runs(owner, name, settings.GITHUB_SYNC_MAX_RUNS)
    now = timezone.now()

    with transaction.atomic():
        repository, created = _upsert_repository(repo_data)
        workflows = {}
        for item in workflows_data:
            workflows[item["id"]] = _upsert_workflow(repository, item)
        runs_needing_jobs = _store_runs(repository, workflows, runs_data, now)

    result = SyncResult(repository=repository, created=created, workflows=len(workflows), runs=len(runs_data))
    return _finish_sync(result, client, _job_sync_targets(repository, runs_data, runs_needing_jobs))


def quick_sync_repository(repository, client=None):
    """Cheap refresh for auto-refresh: only the newest runs (one request) plus the jobs of
    runs that are new, changed or still in progress. Repository and workflow details are
    left as they were at the last full sync."""
    client = client or GitHubClient()
    runs_data = client.list_runs(repository.owner, repository.name, settings.GITHUB_QUICK_SYNC_RUNS)
    now = timezone.now()
    with transaction.atomic():
        workflows = {workflow.github_id: workflow for workflow in repository.workflows.exclude(github_id=None)}
        runs_needing_jobs = _store_runs(repository, workflows, runs_data, now)
    result = SyncResult(repository=repository, created=False, workflows=len(workflows), runs=len(runs_data))
    # Runs still in progress first: those are what someone watching the dashboard waits for.
    targets = sorted(runs_needing_jobs, key=lambda run: run.status not in ("queued", "running"))
    return _finish_sync(result, client, targets[: settings.GITHUB_SYNC_JOB_RUNS])


def _store_runs(repository, workflows, runs_data, now):
    """Upsert runs and return the ones whose jobs need (re)loading."""
    runs_needing_jobs = []
    for item in runs_data:
        workflow = workflows.get(item.get("workflow_id"))
        if workflow is None:
            workflow = _workflow_from_run(repository, item)
            workflows[item.get("workflow_id")] = workflow
        run, needs_jobs = _upsert_run(workflow, item, now)
        if needs_jobs:
            runs_needing_jobs.append(run)
    return runs_needing_jobs


def _finish_sync(result, client, job_targets):
    repository = result.repository
    budget = AnnotationBudget(settings.GITHUB_SYNC_MAX_ANNOTATIONS)
    for run in job_targets:
        try:
            sync_run_jobs(run, client, budget)
            result.runs_with_jobs += 1
        except GitHubRateLimited as error:
            result.warnings.append(f"Job details were not loaded for some runs: {error.message}")
            break
        except GitHubError as error:
            result.warnings.append(f"Run #{run.run_number}: could not load jobs ({error.message})")

    repository.last_synced_at = timezone.now()
    repository.sync_warning = " ".join(result.warnings)[:2000]
    repository.save(update_fields=["last_synced_at", "sync_warning"])
    result.requests_made = client.requests_made
    result.rate_limit = client.rate_limit
    return result


def _job_sync_targets(repository, runs_data, runs_needing_jobs):
    """Pick which runs load jobs now: the newest runs of the main CI workflow (what the
    dashboard opens on), then the newest runs overall, up to GITHUB_SYNC_JOB_RUNS."""
    limit = settings.GITHUB_SYNC_JOB_RUNS
    if limit <= 0:
        return []
    ranked = ranked_workflows(workflows_with_stats().filter(repository=repository))
    primary = ranked[0].github_id if ranked else None
    ordered_ids = [item["id"] for item in runs_data if item.get("workflow_id") == primary][:PRIMARY_WORKFLOW_JOB_RUNS]
    ordered_ids += [item["id"] for item in runs_data[:limit] if item["id"] not in ordered_ids]
    pending = {run.github_id: run for run in runs_needing_jobs}
    return [pending[run_id] for run_id in ordered_ids[:limit] if run_id in pending]


def _upsert_repository(data):
    repository = (
        Repository.objects.filter(github_id=data["id"]).first()
        or Repository.objects.filter(full_name__iexact=data["full_name"]).first()
    )
    created = repository is None
    if created:
        repository = Repository()
    elif repository.source != Repository.Source.GITHUB:
        # Replace sample records that happen to use this name with real data.
        repository.workflows.all().delete()
    repository.github_id = data["id"]
    repository.owner = data["owner"]["login"]
    repository.name = data["name"]
    repository.full_name = data["full_name"]
    repository.visibility = data.get("visibility") or ("private" if data.get("private") else "public")
    repository.html_url = data.get("html_url") or ""
    repository.description = (data.get("description") or "")[:500]
    repository.default_branch = data.get("default_branch") or ""
    repository.source = Repository.Source.GITHUB
    repository.save()
    return repository, created


def _upsert_workflow(repository, data):
    path = data.get("path") or ""
    workflow, _ = Workflow.objects.update_or_create(
        repository=repository,
        github_id=data["id"],
        defaults={
            "name": (data.get("name") or path.rsplit("/", 1)[-1] or f"Workflow {data['id']}")[:150],
            "file_name": path[:255],
            "state": (data.get("state") or "")[:40],
            "is_active": data.get("state") == "active",
            "html_url": data.get("html_url") or "",
        },
    )
    return workflow


def _workflow_from_run(repository, run):
    path = run.get("path") or ""
    workflow, _ = Workflow.objects.get_or_create(
        repository=repository,
        github_id=run.get("workflow_id"),
        defaults={"name": (run.get("name") or path or "Workflow")[:150], "file_name": path[:255], "state": "unknown", "is_active": False},
    )
    return workflow


def _upsert_run(workflow, data, now):
    status = map_status(data.get("status"), data.get("conclusion"))
    created_at = _dt(data.get("created_at")) or now
    started_at = _dt(data.get("run_started_at")) or created_at
    updated_at = _dt(data.get("updated_at"))
    completed = data.get("status") == "completed"
    attempt = data.get("run_attempt") or 1
    run = (
        PipelineRun.objects.filter(github_id=data["id"]).first()
        or PipelineRun.objects.filter(workflow=workflow, run_number=data["run_number"]).first()
    )
    # A finished run only changes when it is re-run (new attempt) or its result changes;
    # a later ``updated_at`` on its own is housekeeping and does not need jobs re-downloaded.
    changed = run is None or run.status in ("queued", "running") or run.status != status or run.run_attempt != attempt
    keep_job_timing = not changed and run.jobs_synced_at is not None
    if run is None:
        run = PipelineRun(workflow=workflow, run_number=data["run_number"])
    event = data.get("event") or ""
    actor = data.get("triggering_actor") or data.get("actor") or {}
    head_commit = data.get("head_commit") or {}
    run.workflow = workflow
    run.github_id = data["id"]
    run.run_attempt = attempt
    run.commit_sha = (data.get("head_sha") or "")[:40]
    run.commit_message = _first_line(head_commit.get("message") or data.get("display_title"))
    run.branch = (data.get("head_branch") or "")[:255]
    run.status = status
    run.event = event[:50]
    run.trigger = EVENT_TRIGGER.get(event, PipelineRun.Trigger.OTHER)
    run.actor = (actor.get("login") or "")[:100]
    run.logs_url = data.get("html_url") or ""
    run.created_at = created_at
    run.started_at = started_at
    run.github_updated_at = updated_at
    if not keep_job_timing:
        estimate = _seconds(started_at, updated_at if completed else now)
        plausible = estimate <= MAX_ESTIMATED_RUN_SECONDS or not completed
        run.duration_seconds = estimate if plausible else 0
        run.completed_at = (updated_at if plausible else None) if completed else None
    if changed:
        run.jobs_synced_at = None
        run.failure_summary = (
            f"The workflow run concluded with “{data.get('conclusion')}”. Open the run to load job details."
            if status == "failure" else ""
        )
    run.save()
    return run, changed or run.jobs_synced_at is None


def sync_run_jobs(run, client=None, budget=None):
    """Replace a run's stages with its GitHub jobs (and their steps)."""
    client = client or GitHubClient()
    budget = budget or AnnotationBudget(settings.GITHUB_SYNC_MAX_ANNOTATIONS)
    repository = run.workflow.repository
    jobs = client.list_jobs(repository.owner, repository.name, run.github_id)
    # GitHub lists parallel jobs in no particular order; ordering by start time makes the
    # stage flow read left to right (jobs that never started go last).
    jobs = sorted(jobs, key=lambda job: (job.get("started_at") is None, job.get("started_at") or "", job.get("id") or 0))
    now = timezone.now()
    stages, failed = [], []
    for order, job in enumerate(jobs, start=1):
        status = map_status(job.get("status"), job.get("conclusion"))
        started_at, completed_at = _dt(job.get("started_at")), _dt(job.get("completed_at"))
        steps = [
            {
                "number": step.get("number"),
                "name": (step.get("name") or "")[:200],
                "status": map_status(step.get("status"), step.get("conclusion")),
                "duration_seconds": _seconds(_dt(step.get("started_at")), _dt(step.get("completed_at"))),
            }
            for step in job.get("steps") or []
        ]
        failure_message = ""
        if status == "failure":
            failure_message = _job_failure_message(client, repository, job, steps, budget)
            failed.append((job.get("name") or "Job", failure_message))
        labels = job.get("labels") or []
        runner = labels[0] if labels else (job.get("runner_name") or "")
        detail = " · ".join(part for part in [f"{len(steps)} steps" if steps else "", runner] if part)
        stages.append(PipelineStage(
            run=run,
            name=(job.get("name") or f"Job {order}")[:255],
            detail=detail[:180],
            order=order,
            status=status,
            duration_seconds=_seconds(started_at, completed_at if completed_at else (now if status == "running" else None)),
            failure_message=failure_message,
            logs_url=job.get("html_url") or "",
            github_id=job.get("id"),
            started_at=started_at,
            completed_at=completed_at,
            steps=steps,
        ))

    with transaction.atomic():
        run.stages.all().delete()
        PipelineStage.objects.bulk_create(stages)
        if run.status == "failure" and failed:
            name, message = failed[0]
            extra = f" ({len(failed) - 1} more failed job{'s' if len(failed) > 2 else ''}.)" if len(failed) > 1 else ""
            run.failure_summary = f"{name} failed. {message}{extra}"[:2000]
        elif run.status == "failure":
            run.failure_summary = run.failure_summary.replace(" Open the run to load job details.", "")
        # Job timings are the reliable source for how long the run took (wall-clock span).
        starts = [stage.started_at for stage in stages if stage.started_at]
        ends = [stage.completed_at for stage in stages if stage.completed_at]
        if starts and run.status not in ("queued", "running") and ends:
            run.duration_seconds = _seconds(min(starts), max(ends))
            run.completed_at = max(ends)
        elif starts and run.status == "running":
            run.duration_seconds = _seconds(min(starts), now)
        run.jobs_synced_at = timezone.now()
        run.save(update_fields=["failure_summary", "jobs_synced_at", "duration_seconds", "completed_at"])
    return stages


def _job_failure_message(client, repository, job, steps, budget):
    parts = []
    failed_steps = [step["name"] for step in steps if step["status"] == "failure"]
    if failed_steps:
        parts.append(f"Failed at step “{failed_steps[0]}”.")
    if job.get("id") and budget.take():
        try:
            annotations = client.list_annotations(repository.owner, repository.name, job["id"])
        except GitHubRateLimited:
            raise
        except GitHubError:
            annotations = []
        messages = []
        for annotation in annotations:
            if annotation.get("annotation_level") != "failure":
                continue
            message = " ".join((annotation.get("message") or "").split())[:300]
            if message and message not in messages:
                messages.append(message)
        parts.extend(messages[:3])
    return " ".join(parts) or f"Job concluded with “{job.get('conclusion') or 'failure'}”."


def ensure_run_jobs(run):
    """Load job details for a GitHub run on demand. Returns an error message or ``None``."""
    repository = run.workflow.repository
    if repository.source != Repository.Source.GITHUB or not run.github_id:
        return None
    if run.jobs_synced_at and run.status not in ("queued", "running"):
        return None
    try:
        sync_run_jobs(run, GitHubClient(), AnnotationBudget(5))
    except GitHubError as error:
        return error.message
    return None


TIMESTAMP_PREFIX = re.compile(r"^﻿?\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z ?")
ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def log_excerpt(text, before=60, after=20):
    """Return the part of a job log around the first ``##[error]`` line (or its tail)."""
    lines = [ANSI_ESCAPE.sub("", TIMESTAMP_PREFIX.sub("", line)) for line in text.splitlines()]
    errors = [index for index, line in enumerate(lines) if "##[error]" in line]
    if errors:
        start, end = max(0, errors[0] - before), min(len(lines), errors[0] + after)
    else:
        start, end = max(0, len(lines) - (before + after)), len(lines)
    return {
        "lines": lines[start:end],
        "first_line_number": start + 1,
        "total_lines": len(lines),
        "error_line_numbers": [index + 1 for index in errors if start <= index < end],
    }
