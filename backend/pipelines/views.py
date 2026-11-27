from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError
from django.db.models import Avg, Count, F
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import generics, status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle

from .github import GitHubClient, GitHubError
from .models import PipelineRun, PipelineStage, Repository
from .serializers import PipelineRunSerializer, RepositorySerializer, WorkflowSerializer
from .sync import (
    InvalidRepository, ensure_run_jobs, log_excerpt, parse_repository, quick_sync_repository,
    ranked_workflows, sync_repository, workflows_with_stats,
)


class GitHubThrottle(SimpleRateThrottle):
    """Limits endpoints that call GitHub so a client cannot burn through the API quota."""

    scope = "github"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


def run_queryset():
    return PipelineRun.objects.select_related("workflow", "workflow__repository").prefetch_related("stages")


def repository_queryset():
    return Repository.objects.annotate(
        workflow_count=Count("workflows", distinct=True),
        run_count=Count("workflows__runs", distinct=True),
    ).order_by(F("last_synced_at").desc(nulls_last=True), "full_name")


def workflow_queryset():
    return workflows_with_stats()


def github_error_response(error):
    payload = {"detail": error.message}
    reset_at = getattr(error, "reset_at", None)
    if reset_at:
        payload["rate_limit_reset_at"] = reset_at
    return Response(payload, status=error.status_code)


@api_view(["GET"])
@permission_classes([AllowAny])
def health(request):
    return Response({"status": "ok", "service": "cicd-pipeline-visualizer-api"})


@ensure_csrf_cookie
@api_view(["GET"])
@permission_classes([AllowAny])
def github_status(request):
    """Whether a token is configured and how much of the GitHub API quota is left."""
    rate_limit, error = None, None
    try:
        rate_limit = GitHubClient().get_rate_limit()
    except GitHubError as exc:
        error = exc.message
    return Response({
        "token_configured": bool(settings.GITHUB_TOKEN),
        "api_url": settings.GITHUB_API_URL,
        "rate_limit": rate_limit,
        "error": error,
        "sync_max_runs": settings.GITHUB_SYNC_MAX_RUNS,
        "sync_job_runs": settings.GITHUB_SYNC_JOB_RUNS,
    })


class RepositoryList(generics.ListAPIView):
    serializer_class = RepositorySerializer

    def get_queryset(self):
        return repository_queryset()


class RepositoryDetail(generics.RetrieveDestroyAPIView):
    serializer_class = RepositorySerializer

    def get_queryset(self):
        return repository_queryset()


def _sync_response(owner, name, repository=None):
    try:
        result = quick_sync_repository(repository) if repository else sync_repository(owner, name)
    except GitHubError as error:
        return github_error_response(error)
    except IntegrityError:
        return Response({"detail": "This repository is already being synced. Try again in a moment."}, status=status.HTTP_409_CONFLICT)
    repository = repository_queryset().get(pk=result.repository.pk)
    return Response({
        "repository": RepositorySerializer(repository).data,
        "workflows": result.workflows,
        "runs": result.runs,
        "runs_with_jobs": result.runs_with_jobs,
        "warnings": result.warnings,
        "github_requests": result.requests_made,
        "rate_limit": result.rate_limit,
    }, status=status.HTTP_201_CREATED if result.created else status.HTTP_200_OK)


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([GitHubThrottle])
def import_repository(request):
    """Import (or re-sync) any GitHub repository by ``owner/name`` or URL."""
    try:
        owner, name = parse_repository(str(request.data.get("repository", "")))
    except InvalidRepository as error:
        return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)
    return _sync_response(owner, name)


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([GitHubThrottle])
def sync_repository_view(request, pk):
    repository = get_object_or_404(Repository, pk=pk)
    if repository.source != Repository.Source.GITHUB:
        return Response(
            {"detail": "This repository contains sample data, so there is nothing to sync. Import a GitHub repository to see live runs."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    # ?quick=1 is the dashboard's auto-refresh: newest runs only, about 2 GitHub requests.
    quick = request.query_params.get("quick") in {"1", "true"}
    return _sync_response(repository.owner, repository.name, repository if quick else None)


class WorkflowList(generics.ListAPIView):
    serializer_class = WorkflowSerializer

    def get_queryset(self):
        queryset = workflow_queryset()
        repository_id = self.request.query_params.get("repository_id")
        if repository_id:
            queryset = queryset.filter(repository_id=repository_id)
        return ranked_workflows(queryset)


class RunList(generics.ListAPIView):
    serializer_class = PipelineRunSerializer

    def get_queryset(self):
        queryset = run_queryset()
        workflow_id = self.request.query_params.get("workflow_id")
        repository_id = self.request.query_params.get("repository_id")
        status_filter = self.request.query_params.get("status")
        if workflow_id:
            queryset = queryset.filter(workflow_id=workflow_id)
        if repository_id:
            queryset = queryset.filter(workflow__repository_id=repository_id)
        if status_filter:
            queryset = queryset.filter(status=status_filter.lower())
        return queryset[:100]


class RunDetail(generics.RetrieveAPIView):
    """A run with its stages. GitHub runs load their jobs from GitHub the first time they are opened."""

    serializer_class = PipelineRunSerializer

    def get_queryset(self):
        return run_queryset()

    def retrieve(self, request, *args, **kwargs):
        run = self.get_object()
        jobs_error = ensure_run_jobs(run)
        data = self.get_serializer(self.get_queryset().get(pk=run.pk)).data
        if jobs_error:
            data["jobs_error"] = jobs_error
        return Response(data)


@api_view(["GET"])
@permission_classes([AllowAny])
@throttle_classes([GitHubThrottle])
def stage_log(request, pk):
    """Download a GitHub job log and return the lines around the first error."""
    stage = get_object_or_404(PipelineStage.objects.select_related("run__workflow__repository"), pk=pk)
    repository = stage.run.workflow.repository
    if repository.source != Repository.Source.GITHUB or not stage.github_id:
        return Response({"detail": "Logs are only available for jobs imported from GitHub."}, status=status.HTTP_400_BAD_REQUEST)
    try:
        text = GitHubClient().get_job_log(repository.owner, repository.name, stage.github_id)
    except GitHubError as error:
        return github_error_response(error)
    return Response({"stage_id": stage.id, "job_url": stage.logs_url, **log_excerpt(text)})


EMPTY_METRICS = {"total_runs": 0, "success_rate": 0, "average_duration_seconds": 0, "failed_runs": 0}


@api_view(["GET"])
@permission_classes([AllowAny])
def dashboard(request):
    workflows = workflow_queryset()
    repository = None
    repository_id = request.query_params.get("repository_id")
    if repository_id:
        repository = Repository.objects.filter(pk=repository_id).first()
        workflows = workflows.filter(repository_id=repository_id)
    workflow_id = request.query_params.get("workflow_id")
    if workflow_id:
        workflows = workflows.filter(id=workflow_id)
    ranked = ranked_workflows(workflows)
    workflow = ranked[0] if ranked else None
    if workflow is None:
        return Response({
            "repository": RepositorySerializer(repository).data if repository else None,
            "data_source": repository.source if repository else None,
            "workflow": None, "metrics": EMPTY_METRICS, "latest_run": None,
            "recent_runs": [], "execution_trend": [], "branches": [], "updated_at": timezone.now(),
        })

    all_runs = run_queryset().filter(workflow=workflow)
    runs = all_runs
    branch = request.query_params.get("branch")
    if branch and branch != "all":
        runs = runs.filter(branch=branch)
    days = request.query_params.get("days", "7")
    if days in {"7", "30"}:
        runs = runs.filter(created_at__gte=timezone.now() - timedelta(days=int(days)))
    completed = runs.filter(status__in=[PipelineRun.Status.SUCCESS, PipelineRun.Status.FAILURE, PipelineRun.Status.CANCELLED])
    # 0 means GitHub gave no usable timing for the run yet, so it is left out of the average.
    aggregate = completed.filter(duration_seconds__gt=0).aggregate(average=Avg("duration_seconds"))
    completed_count = completed.count()
    success_count = completed.filter(status=PipelineRun.Status.SUCCESS).count()
    metrics = {
        "total_runs": runs.count(),
        "success_rate": round(success_count / completed_count * 100, 1) if completed_count else 0,
        "average_duration_seconds": round(aggregate["average"] or 0),
        "failed_runs": runs.filter(status=PipelineRun.Status.FAILURE).count(),
    }
    latest = runs.first()
    try:
        limit = max(1, min(int(request.query_params.get("limit", 10)), 100))
    except (TypeError, ValueError):
        limit = 10
    recent = list(runs[:limit])
    branches = sorted(set(PipelineRun.objects.filter(workflow=workflow).exclude(branch="").values_list("branch", flat=True)))
    return Response({
        "repository": RepositorySerializer(workflow.repository).data,
        "data_source": workflow.repository.source,
        "workflow": WorkflowSerializer(workflow).data,
        "metrics": metrics,
        "latest_run": PipelineRunSerializer(latest).data if latest else None,
        "recent_runs": PipelineRunSerializer(recent, many=True).data,
        "execution_trend": [{"id": run.id, "run_number": run.run_number, "duration_seconds": run.duration_seconds, "status": run.status} for run in reversed(recent)],
        "branches": branches,
        "updated_at": timezone.now(),
    })
