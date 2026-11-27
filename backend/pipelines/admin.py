from django.contrib import admin
from .models import PipelineRun, PipelineStage, Repository, Workflow


class PipelineStageInline(admin.TabularInline):
    model = PipelineStage
    extra = 0


@admin.register(PipelineRun)
class PipelineRunAdmin(admin.ModelAdmin):
    list_display = ("run_number", "workflow", "status", "branch", "event", "duration_seconds", "created_at")
    list_filter = ("status", "trigger", "workflow__repository", "workflow")
    search_fields = ("commit_sha", "commit_message", "branch")
    inlines = [PipelineStageInline]


@admin.register(Repository)
class RepositoryAdmin(admin.ModelAdmin):
    list_display = ("full_name", "source", "visibility", "last_synced_at")
    list_filter = ("source",)


@admin.register(Workflow)
class WorkflowAdmin(admin.ModelAdmin):
    list_display = ("name", "repository", "file_name", "state", "is_active")
    list_filter = ("repository",)
