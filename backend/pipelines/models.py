from django.db import models


class Repository(models.Model):
    class Source(models.TextChoices):
        SAMPLE = "sample", "Sample data"
        GITHUB = "github", "GitHub Actions"

    name = models.CharField(max_length=100)
    owner = models.CharField(max_length=100)
    full_name = models.CharField(max_length=201, unique=True)
    visibility = models.CharField(max_length=20, default="public")
    html_url = models.URLField(blank=True)
    # Records only come from GitHub when the importer creates them; anything else
    # (seed data, admin entries) is treated as sample data and labelled as such.
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.SAMPLE)
    github_id = models.BigIntegerField(null=True, blank=True, unique=True)
    description = models.CharField(max_length=500, blank=True)
    default_branch = models.CharField(max_length=150, blank=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    sync_warning = models.TextField(blank=True)

    def __str__(self):
        return self.full_name


class Workflow(models.Model):
    repository = models.ForeignKey(Repository, related_name="workflows", on_delete=models.CASCADE)
    name = models.CharField(max_length=150)
    file_name = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    github_id = models.BigIntegerField(null=True, blank=True)
    state = models.CharField(max_length=40, blank=True)
    html_url = models.URLField(blank=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["repository", "github_id"],
                condition=models.Q(github_id__isnull=False),
                name="unique_github_workflow_per_repository",
            ),
        ]

    def __str__(self):
        return f"{self.repository.full_name} · {self.name}"


class PipelineRun(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        SUCCESS = "success", "Successful"
        FAILURE = "failure", "Failed"
        CANCELLED = "cancelled", "Cancelled"
        SKIPPED = "skipped", "Skipped"

    class Trigger(models.TextChoices):
        PUSH = "push", "Push"
        PULL_REQUEST = "pull_request", "Pull request"
        MANUAL = "manual", "Manual"
        SCHEDULE = "schedule", "Schedule"
        OTHER = "other", "Other"

    workflow = models.ForeignKey(Workflow, related_name="runs", on_delete=models.CASCADE)
    run_number = models.PositiveIntegerField()
    commit_sha = models.CharField(max_length=40, blank=True)
    commit_message = models.CharField(max_length=255, blank=True)
    branch = models.CharField(max_length=255, default="main")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.QUEUED)
    trigger = models.CharField(max_length=20, choices=Trigger.choices, default=Trigger.PUSH)
    event = models.CharField(max_length=50, blank=True)
    actor = models.CharField(max_length=100, blank=True)
    duration_seconds = models.PositiveIntegerField(default=0)
    failure_summary = models.TextField(blank=True)
    logs_url = models.URLField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField()
    github_id = models.BigIntegerField(null=True, blank=True, unique=True)
    run_attempt = models.PositiveIntegerField(default=1)
    github_updated_at = models.DateTimeField(null=True, blank=True)
    jobs_synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-run_number"]
        unique_together = [("workflow", "run_number")]

    def __str__(self):
        return f"{self.workflow.name} #{self.run_number}"


class PipelineStage(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        SUCCESS = "success", "Successful"
        FAILURE = "failure", "Failed"
        SKIPPED = "skipped", "Skipped"
        CANCELLED = "cancelled", "Cancelled"

    run = models.ForeignKey(PipelineRun, related_name="stages", on_delete=models.CASCADE)
    name = models.CharField(max_length=255)
    detail = models.CharField(max_length=180, blank=True)
    order = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.QUEUED)
    duration_seconds = models.PositiveIntegerField(default=0)
    failure_message = models.TextField(blank=True)
    logs_url = models.URLField(blank=True)
    github_id = models.BigIntegerField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    steps = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["order"]
        unique_together = [("run", "order")]

    def __str__(self):
        return f"{self.run} · {self.name}"
