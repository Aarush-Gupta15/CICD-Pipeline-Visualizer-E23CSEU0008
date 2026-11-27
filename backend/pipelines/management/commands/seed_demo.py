from datetime import timedelta
from django.core.management.base import BaseCommand
from django.utils import timezone
from pipelines.models import PipelineRun, PipelineStage, Repository, Workflow

# Sample data for trying the dashboard offline. It belongs to a fictional repository and is
# stored with source="sample", so the UI labels it as sample data. Real data comes from
# `python manage.py sync_github owner/name` or the "Import repository" box in the dashboard.
SAMPLE_REPOSITORY = "sample-org/sample-web-app"
LEGACY_SAMPLE_REPOSITORY = "Aarush-Gupta15/CICD-Pipeline-Visualizer-E23CSEU0008"

RUNS = [
    (142, "a82f91c", "Fix checkout flow on mobile", "failure", 272, "push", "main", "Docker image build failed: base image manifest not found"),
    (141, "7bc921a", "Add product filters", "success", 228, "push", "main", ""),
    (140, "12de81a", "Update dependencies", "success", 242, "pull_request", "feature/search", ""),
    (139, "f3c82bd", "Refactor API client", "success", 235, "push", "main", ""),
    (138, "c9d14ee", "Add dark mode tokens", "success", 251, "pull_request", "feature/theme", ""),
]
STAGES = [
    ("Build frontend", "npm ci · vite build", 42), ("Test Django API", "manage.py test", 72),
    ("Security scans", "npm audit · pip-audit · Trivy", 38), ("Build Docker images", "API + web images", 65),
]


class Command(BaseCommand):
    help = "Create a fictional sample repository, workflow, and run history (labelled as sample data)."

    def handle(self, *args, **options):
        legacy = Repository.objects.filter(full_name=LEGACY_SAMPLE_REPOSITORY, source=Repository.Source.SAMPLE)
        if legacy.exists():
            legacy.delete()
            self.stdout.write(f"Removed old sample records that used the real name {LEGACY_SAMPLE_REPOSITORY}.")
        repo, _ = Repository.objects.update_or_create(
            full_name=SAMPLE_REPOSITORY,
            defaults={"owner": "sample-org", "name": "sample-web-app", "visibility": "public", "html_url": "", "source": Repository.Source.SAMPLE,
                      "description": "Fictional repository used to demo the dashboard without GitHub access."},
        )
        workflow, _ = Workflow.objects.get_or_create(repository=repo, name="CI / CD Pipeline", defaults={"file_name": ".github/workflows/ci.yml"})
        now = timezone.now()
        for index, (number, sha, message, status, duration, trigger, branch, failure) in enumerate(RUNS):
            run, _ = PipelineRun.objects.update_or_create(
                workflow=workflow, run_number=number,
                defaults={"commit_sha": sha, "commit_message": message, "status": status, "duration_seconds": duration, "trigger": trigger, "branch": branch, "actor": "sample-user", "failure_summary": failure, "started_at": now-timedelta(hours=index+1, seconds=duration), "completed_at": now-timedelta(hours=index+1), "created_at": now-timedelta(hours=index+1)},
            )
            PipelineStage.objects.filter(run=run).delete()
            for order, (name, detail, seconds) in enumerate(STAGES, start=1):
                stage_status = "failure" if status == "failure" and name == "Build Docker images" else "success"
                stage_failure = failure if stage_status == "failure" else ""
                PipelineStage.objects.create(run=run, name=name, detail=detail, order=order, status=stage_status, duration_seconds=seconds, failure_message=stage_failure)
        self.stdout.write(self.style.SUCCESS(f"Sample repository {SAMPLE_REPOSITORY} with five runs is ready (labelled as sample data)."))
