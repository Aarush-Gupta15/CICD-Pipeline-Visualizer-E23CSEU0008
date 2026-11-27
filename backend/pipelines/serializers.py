from rest_framework import serializers
from .models import PipelineRun, PipelineStage, Repository, Workflow


class PipelineStageSerializer(serializers.ModelSerializer):
    class Meta:
        model = PipelineStage
        fields = ["id", "name", "detail", "order", "status", "duration_seconds", "failure_message", "logs_url", "started_at", "completed_at", "steps"]


class PipelineRunSerializer(serializers.ModelSerializer):
    stages = PipelineStageSerializer(many=True, read_only=True)
    jobs_synced = serializers.SerializerMethodField()

    class Meta:
        model = PipelineRun
        fields = ["id", "run_number", "run_attempt", "commit_sha", "commit_message", "branch", "status", "trigger", "event", "actor", "duration_seconds", "failure_summary", "logs_url", "started_at", "completed_at", "created_at", "jobs_synced", "stages"]

    def get_jobs_synced(self, run):
        # Sample runs are created with their stages, so they always count as loaded.
        return run.github_id is None or run.jobs_synced_at is not None


class WorkflowSerializer(serializers.ModelSerializer):
    repository = serializers.CharField(source="repository.full_name", read_only=True)
    run_count = serializers.IntegerField(read_only=True, default=None)
    last_run_at = serializers.DateTimeField(read_only=True, default=None)

    class Meta:
        model = Workflow
        fields = ["id", "name", "file_name", "is_active", "state", "html_url", "repository", "run_count", "last_run_at"]


class RepositorySerializer(serializers.ModelSerializer):
    workflow_count = serializers.IntegerField(read_only=True, default=None)
    run_count = serializers.IntegerField(read_only=True, default=None)

    class Meta:
        model = Repository
        fields = ["id", "name", "owner", "full_name", "visibility", "html_url", "source", "description", "default_branch", "last_synced_at", "sync_warning", "workflow_count", "run_count"]
