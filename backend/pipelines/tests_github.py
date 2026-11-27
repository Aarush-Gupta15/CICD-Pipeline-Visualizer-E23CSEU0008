"""Tests for the GitHub Actions integration. No test touches the network."""

import io
import urllib.error
from datetime import datetime, timedelta, timezone as dt_timezone
from email.message import Message
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from .github import GitHubClient, GitHubError, GitHubNotFound, GitHubRateLimited
from .models import PipelineRun, PipelineStage, Repository, Workflow
from .sync import InvalidRepository, log_excerpt, map_status, parse_repository, sync_repository

NOW = datetime.now(dt_timezone.utc).replace(microsecond=0)


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def repo_payload(owner="octo-org", name="web-app", repo_id=9001):
    return {
        "id": repo_id, "name": name, "full_name": f"{owner}/{name}", "owner": {"login": owner},
        "private": False, "visibility": "public", "html_url": f"https://github.com/{owner}/{name}",
        "description": "A web app", "default_branch": "main",
    }


def run_payload(run_id, number, *, workflow_id=11, status="completed", conclusion="success", event="push",
                branch="main", minutes_ago=60, duration=120, attempt=1):
    created = NOW - timedelta(minutes=minutes_ago)
    return {
        "id": run_id, "run_number": number, "run_attempt": attempt, "workflow_id": workflow_id,
        "name": "CI", "path": ".github/workflows/ci.yml", "status": status, "conclusion": conclusion,
        "event": event, "head_branch": branch, "head_sha": f"{run_id:040d}", "display_title": f"Run {number}",
        "head_commit": {"message": f"Commit for run {number}\n\nLonger body text"},
        "actor": {"login": "dev"}, "triggering_actor": {"login": "dev"},
        "html_url": f"https://github.com/octo-org/web-app/actions/runs/{run_id}",
        "created_at": iso(created), "run_started_at": iso(created),
        "updated_at": iso(created + timedelta(seconds=duration)),
    }


def job_payload(job_id, name, *, conclusion="success", status="completed", failed_step=None):
    start = NOW - timedelta(minutes=30)
    steps = [
        {"number": 1, "name": "Set up job", "status": "completed", "conclusion": "success",
         "started_at": iso(start), "completed_at": iso(start + timedelta(seconds=2))},
        {"number": 2, "name": failed_step or "Run tests", "status": "completed",
         "conclusion": "failure" if failed_step else "success",
         "started_at": iso(start + timedelta(seconds=2)), "completed_at": iso(start + timedelta(seconds=40))},
    ]
    return {
        "id": job_id, "name": name, "status": status, "conclusion": conclusion,
        "started_at": iso(start), "completed_at": iso(start + timedelta(seconds=45)),
        "html_url": f"https://github.com/octo-org/web-app/actions/runs/1/job/{job_id}",
        "labels": ["ubuntu-latest"], "steps": steps,
    }


class FakeGitHubClient:
    """Stands in for GitHubClient with canned responses and call counters."""

    def __init__(self, runs=None, jobs=None, annotations=None, workflows=None, repo=None):
        self.repo = repo or repo_payload()
        self.workflows = workflows if workflows is not None else [
            {"id": 11, "name": "CI", "path": ".github/workflows/ci.yml", "state": "active", "html_url": "https://github.com/octo-org/web-app/actions/workflows/ci.yml"},
            {"id": 12, "name": "Release", "path": ".github/workflows/release.yml", "state": "disabled_manually", "html_url": ""},
        ]
        self.runs = runs if runs is not None else [
            run_payload(503, 3, conclusion="failure", minutes_ago=10, duration=95),
            run_payload(502, 2, event="pull_request", branch="feature/login", minutes_ago=120, duration=80),
            run_payload(501, 1, event="workflow_dispatch", minutes_ago=60 * 24 * 3, duration=60),
        ]
        self.jobs = jobs if jobs is not None else {
            503: [job_payload(7001, "Build"), job_payload(7002, "Test", conclusion="failure", failed_step="Run API tests")],
            502: [job_payload(7003, "Build"), job_payload(7004, "Test")],
            501: [job_payload(7005, "Build")],
        }
        self.annotations = annotations if annotations is not None else {
            7002: [{"annotation_level": "failure", "message": "Process completed with exit code 1."},
                   {"annotation_level": "warning", "message": "Node 20 is deprecated"}],
        }
        self.requests_made = 0
        self.rate_limit = {"limit": 5000, "remaining": 4990, "reset_at": NOW}
        self.job_calls = []
        self.fail_jobs_with = None

    def get_repository(self, owner, name):
        self.requests_made += 1
        if (owner, name) != (self.repo["owner"]["login"], self.repo["name"]):
            raise GitHubNotFound(f"Repository {owner}/{name} was not found on GitHub.")
        return self.repo

    def list_workflows(self, owner, name):
        self.requests_made += 1
        return self.workflows

    def list_runs(self, owner, name, limit):
        self.requests_made += 1
        return self.runs[:limit]

    def list_jobs(self, owner, name, run_id):
        self.requests_made += 1
        self.job_calls.append(run_id)
        if self.fail_jobs_with:
            raise self.fail_jobs_with
        return self.jobs.get(run_id, [])

    def list_annotations(self, owner, name, check_run_id):
        self.requests_made += 1
        return self.annotations.get(check_run_id, [])


class ParsingTests(TestCase):
    def test_accepts_slugs_urls_and_git_remotes(self):
        cases = {
            "vitejs/vite": ("vitejs", "vite"),
            " https://github.com/django/django ": ("django", "django"),
            "https://github.com/Aarush-Gupta15/CICD-Pipeline-Visualizer-E23CSEU0008/actions/runs/1": ("Aarush-Gupta15", "CICD-Pipeline-Visualizer-E23CSEU0008"),
            "github.com/psf/requests.git": ("psf", "requests"),
            "git@github.com:octo-org/web.app.git": ("octo-org", "web.app"),
            "https://www.github.com/a/b/": ("a", "b"),
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(parse_repository(value), expected)

    def test_rejects_invalid_or_non_github_input(self):
        for value in ["", "justaname", "https://gitlab.com/a/b", "https://github.com/onlyowner", "a/b/../c", "../..", "own er/repo", "a/b?x=1"]:
            with self.subTest(value=value), self.assertRaises(InvalidRepository):
                parse_repository(value)

    def test_other_git_hosts_get_a_clear_message(self):
        with self.assertRaisesMessage(InvalidRepository, "Only github.com"):
            parse_repository("gitlab.com/foo/bar")

    def test_status_mapping(self):
        self.assertEqual(map_status("in_progress", None), "running")
        self.assertEqual(map_status("queued", None), "queued")
        self.assertEqual(map_status("waiting", None), "queued")
        self.assertEqual(map_status("completed", "success"), "success")
        self.assertEqual(map_status("completed", "timed_out"), "failure")
        self.assertEqual(map_status("completed", "cancelled"), "cancelled")
        self.assertEqual(map_status("completed", "skipped"), "skipped")


@override_settings(GITHUB_SYNC_MAX_RUNS=100, GITHUB_SYNC_JOB_RUNS=10, GITHUB_SYNC_MAX_ANNOTATIONS=5)
class SyncTests(TestCase):
    def test_sync_imports_repository_workflows_runs_jobs_and_steps(self):
        client = FakeGitHubClient()
        result = sync_repository("octo-org", "web-app", client=client)

        repository = result.repository
        self.assertTrue(result.created)
        self.assertEqual(repository.source, "github")
        self.assertEqual(repository.full_name, "octo-org/web-app")
        self.assertIsNotNone(repository.last_synced_at)
        self.assertEqual(Workflow.objects.filter(repository=repository).count(), 2)
        self.assertEqual(PipelineRun.objects.count(), 3)
        self.assertEqual(result.runs_with_jobs, 3)

        failed = PipelineRun.objects.get(github_id=503)
        self.assertEqual(failed.status, "failure")
        self.assertEqual(failed.trigger, "push")
        self.assertEqual(failed.duration_seconds, 45)  # wall-clock span of its jobs, not updated_at
        self.assertEqual(failed.commit_message, "Commit for run 3")
        self.assertEqual([stage.name for stage in failed.stages.all()], ["Build", "Test"])
        test_stage = failed.stages.get(name="Test")
        self.assertEqual(test_stage.status, "failure")
        self.assertEqual(test_stage.detail, "2 steps · ubuntu-latest")
        self.assertEqual(test_stage.steps[1]["name"], "Run API tests")
        self.assertEqual(test_stage.steps[1]["status"], "failure")
        self.assertIn("Run API tests", test_stage.failure_message)
        self.assertIn("exit code 1", test_stage.failure_message)
        self.assertNotIn("deprecated", test_stage.failure_message)
        self.assertTrue(failed.failure_summary.startswith("Test failed."))

        self.assertEqual(PipelineRun.objects.get(github_id=502).trigger, "pull_request")
        self.assertEqual(PipelineRun.objects.get(github_id=502).branch, "feature/login")
        self.assertEqual(PipelineRun.objects.get(github_id=501).trigger, "manual")

    def test_stages_follow_job_start_order(self):
        early, late, never = job_payload(1, "Build"), job_payload(2, "Deploy"), job_payload(3, "Notify", status="queued", conclusion=None)
        late["started_at"] = iso(NOW - timedelta(minutes=5))
        never["started_at"] = None
        client = FakeGitHubClient(runs=[run_payload(600, 1)], jobs={600: [never, late, early]})
        sync_repository("octo-org", "web-app", client=client)
        self.assertEqual(list(PipelineStage.objects.filter(run__github_id=600).values_list("name", flat=True)), ["Build", "Deploy", "Notify"])

    def test_late_updated_at_does_not_inflate_durations_or_trigger_refetches(self):
        stale = run_payload(900, 9, conclusion="failure", minutes_ago=60 * 24 * 31, duration=60)
        stale["updated_at"] = iso(NOW - timedelta(days=1))  # GitHub touched it 30 days later
        unloaded = run_payload(901, 8, conclusion="failure", minutes_ago=60 * 24 * 32, duration=60)
        unloaded["updated_at"] = iso(NOW - timedelta(days=2))
        client = FakeGitHubClient(runs=[stale, unloaded], jobs={900: [job_payload(1, "Build")], 901: []})
        with self.settings(GITHUB_SYNC_JOB_RUNS=1):
            sync_repository("octo-org", "web-app", client=client)
        self.assertEqual(PipelineRun.objects.get(github_id=900).duration_seconds, 45)
        no_jobs_yet = PipelineRun.objects.get(github_id=901)
        self.assertEqual(no_jobs_yet.duration_seconds, 0)
        self.assertIsNone(no_jobs_yet.completed_at)

        client.job_calls.clear()
        stale["updated_at"] = iso(NOW)
        with self.settings(GITHUB_SYNC_JOB_RUNS=1):
            sync_repository("octo-org", "web-app", client=client)
        self.assertEqual(client.job_calls, [])
        self.assertEqual(PipelineRun.objects.get(github_id=900).duration_seconds, 45)

        dashboard = APIClient().get("/api/dashboard/?days=all")
        self.assertEqual(dashboard.data["metrics"]["average_duration_seconds"], 45)

    def test_main_ci_workflow_runs_load_jobs_before_bot_runs(self):
        client = FakeGitHubClient()
        client.workflows.append({"id": 13, "name": "Lock Threads", "path": ".github/workflows/lock.yml", "state": "active", "html_url": ""})
        bot_runs = [run_payload(700 + n, n + 1, workflow_id=13, event="schedule", minutes_ago=n + 1) for n in range(3)]
        client.runs[:0] = bot_runs
        with self.settings(GITHUB_SYNC_JOB_RUNS=4):
            sync_repository("octo-org", "web-app", client=client)
        self.assertEqual(client.job_calls, [503, 502, 501, 700])

    def test_resync_is_idempotent_and_skips_unchanged_completed_runs(self):
        client = FakeGitHubClient()
        sync_repository("octo-org", "web-app", client=client)
        client.job_calls.clear()

        client.runs.insert(0, run_payload(504, 4, status="in_progress", conclusion=None, minutes_ago=1))
        client.jobs[504] = [job_payload(7006, "Build", status="in_progress", conclusion=None)]
        result = sync_repository("octo-org", "web-app", client=client)

        self.assertFalse(result.created)
        self.assertEqual(Repository.objects.count(), 1)
        self.assertEqual(PipelineRun.objects.count(), 4)
        self.assertEqual(PipelineStage.objects.filter(run__github_id=503).count(), 2)
        self.assertEqual(client.job_calls, [504])
        self.assertEqual(PipelineRun.objects.get(github_id=504).status, "running")

    def test_only_most_recent_runs_load_jobs_during_sync(self):
        with self.settings(GITHUB_SYNC_JOB_RUNS=1):
            client = FakeGitHubClient()
            result = sync_repository("octo-org", "web-app", client=client)
        self.assertEqual(client.job_calls, [503])
        self.assertEqual(result.runs_with_jobs, 1)
        older = PipelineRun.objects.get(github_id=501)
        self.assertIsNone(older.jobs_synced_at)

    def test_sync_replaces_sample_records_with_the_same_name(self):
        sample = Repository.objects.create(owner="octo-org", name="web-app", full_name="octo-org/web-app", source="sample")
        workflow = Workflow.objects.create(repository=sample, name="Fake pipeline")
        PipelineRun.objects.create(workflow=workflow, run_number=142, status="success", created_at=NOW)

        sync_repository("octo-org", "web-app", client=FakeGitHubClient())

        sample.refresh_from_db()
        self.assertEqual(sample.source, "github")
        self.assertFalse(Workflow.objects.filter(name="Fake pipeline").exists())
        self.assertFalse(PipelineRun.objects.filter(run_number=142).exists())

    def test_rate_limit_before_runs_are_fetched_leaves_database_untouched(self):
        client = FakeGitHubClient()
        client.list_runs = mock.Mock(side_effect=GitHubRateLimited("GitHub API rate limit reached."))
        with self.assertRaises(GitHubRateLimited):
            sync_repository("octo-org", "web-app", client=client)
        self.assertEqual(Repository.objects.count(), 0)

    def test_rate_limit_while_loading_jobs_keeps_runs_and_reports_a_warning(self):
        client = FakeGitHubClient()
        client.fail_jobs_with = GitHubRateLimited("GitHub API rate limit reached.")
        result = sync_repository("octo-org", "web-app", client=client)
        self.assertEqual(PipelineRun.objects.count(), 3)
        self.assertEqual(result.runs_with_jobs, 0)
        self.assertEqual(len(client.job_calls), 1)
        self.assertIn("rate limit", result.warnings[0])
        self.assertIn("rate limit", result.repository.sync_warning)


@override_settings(GITHUB_TOKEN="", GITHUB_SYNC_JOB_RUNS=10)
class GitHubEndpointTests(TestCase):
    def setUp(self):
        cache.clear()
        self.api = APIClient()
        self.fake = FakeGitHubClient()
        patcher = mock.patch("pipelines.sync.GitHubClient", return_value=self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_import_endpoint_validates_input(self):
        response = self.api.post("/api/repositories/import/", {"repository": "not a repo"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("not a valid GitHub repository", response.data["detail"])

    def test_import_endpoint_creates_then_resyncs(self):
        response = self.api.post("/api/repositories/import/", {"repository": "https://github.com/octo-org/web-app"}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["repository"]["source"], "github")
        self.assertEqual(response.data["repository"]["run_count"], 3)
        self.assertEqual(response.data["runs"], 3)

        repository_id = response.data["repository"]["id"]
        again = self.api.post(f"/api/repositories/{repository_id}/sync/")
        self.assertEqual(again.status_code, 200)
        self.assertEqual(Repository.objects.count(), 1)

    def test_import_endpoint_reports_missing_repositories_and_rate_limits(self):
        missing = self.api.post("/api/repositories/import/", {"repository": "someone/missing"}, format="json")
        self.assertEqual(missing.status_code, 404)
        self.assertIn("not found", missing.data["detail"])

        reset_at = NOW + timedelta(minutes=20)
        self.fake.get_repository = mock.Mock(side_effect=GitHubRateLimited("GitHub API rate limit reached.", reset_at=reset_at))
        limited = self.api.post("/api/repositories/import/", {"repository": "octo-org/web-app"}, format="json")
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.data["rate_limit_reset_at"], reset_at)

    def test_quick_sync_checks_only_recent_runs_and_in_progress_jobs(self):
        imported = self.api.post("/api/repositories/import/", {"repository": "octo-org/web-app"}, format="json")
        repository_id = imported.data["repository"]["id"]
        self.fake.get_repository = mock.Mock(side_effect=AssertionError("quick sync must not refetch the repository"))
        self.fake.list_workflows = mock.Mock(side_effect=AssertionError("quick sync must not refetch workflows"))
        self.fake.job_calls.clear()
        self.fake.runs.insert(0, run_payload(504, 4, status="in_progress", conclusion=None, minutes_ago=1))
        self.fake.jobs[504] = [job_payload(7006, "Build", status="in_progress", conclusion=None)]

        response = self.api.post(f"/api/repositories/{repository_id}/sync/?quick=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["runs"], 4)
        self.assertEqual(self.fake.job_calls, [504])
        self.assertEqual(PipelineRun.objects.get(github_id=504).status, "running")

    def test_sample_repositories_cannot_be_synced(self):
        sample = Repository.objects.create(owner="sample-org", name="demo", full_name="sample-org/demo")
        response = self.api.post(f"/api/repositories/{sample.pk}/sync/")
        self.assertEqual(response.status_code, 400)
        self.assertIn("sample data", response.data["detail"])

    def test_run_detail_loads_jobs_on_demand(self):
        with self.settings(GITHUB_SYNC_JOB_RUNS=0):
            self.api.post("/api/repositories/import/", {"repository": "octo-org/web-app"}, format="json")
        run = PipelineRun.objects.get(github_id=502)
        self.assertEqual(run.stages.count(), 0)

        listing = self.api.get(f"/api/runs/?repository_id={run.workflow.repository_id}")
        self.assertFalse(next(row for row in listing.data if row["id"] == run.pk)["jobs_synced"])

        detail = self.api.get(f"/api/runs/{run.pk}/")
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(detail.data["jobs_synced"])
        self.assertEqual([stage["name"] for stage in detail.data["stages"]], ["Build", "Test"])
        self.assertEqual(self.fake.job_calls, [502])

        self.api.get(f"/api/runs/{run.pk}/")
        self.assertEqual(self.fake.job_calls, [502])

    def test_run_detail_reports_job_loading_errors_without_failing(self):
        with self.settings(GITHUB_SYNC_JOB_RUNS=0):
            self.api.post("/api/repositories/import/", {"repository": "octo-org/web-app"}, format="json")
        self.fake.fail_jobs_with = GitHubRateLimited("GitHub API rate limit reached.")
        run = PipelineRun.objects.get(github_id=503)
        detail = self.api.get(f"/api/runs/{run.pk}/")
        self.assertEqual(detail.status_code, 200)
        self.assertIn("rate limit", detail.data["jobs_error"])

    def test_dashboard_scopes_to_repository_and_reports_data_source(self):
        Repository.objects.create(owner="sample-org", name="demo", full_name="sample-org/demo")
        imported = self.api.post("/api/repositories/import/", {"repository": "octo-org/web-app"}, format="json")
        repository_id = imported.data["repository"]["id"]

        response = self.api.get(f"/api/dashboard/?repository_id={repository_id}&days=all")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["data_source"], "github")
        self.assertEqual(response.data["workflow"]["name"], "CI")
        self.assertEqual(response.data["branches"], ["feature/login", "main"])
        self.assertEqual(response.data["metrics"]["total_runs"], 3)
        self.assertEqual(response.data["latest_run"]["stages"][1]["steps"][1]["status"], "failure")

        workflows = self.api.get(f"/api/workflows/?repository_id={repository_id}")
        self.assertEqual([row["name"] for row in workflows.data], ["CI"])
        self.assertEqual(workflows.data[0]["run_count"], 3)

    def test_dashboard_defaults_to_the_ci_workflow_rather_than_busy_bot_workflows(self):
        self.fake.workflows.append({"id": 13, "name": "Lock Threads", "path": ".github/workflows/lock.yml", "state": "active", "html_url": ""})
        self.fake.workflows.append({"id": 14, "name": "Dependabot Updates", "path": "dynamic/dependabot/dependabot-updates", "state": "active", "html_url": ""})
        self.fake.runs[:0] = [run_payload(700 + n, n + 1, workflow_id=13, event="schedule", minutes_ago=n + 1) for n in range(4)]
        self.fake.runs.insert(0, run_payload(800, 1, workflow_id=14, event="dynamic", minutes_ago=0))
        imported = self.api.post("/api/repositories/import/", {"repository": "octo-org/web-app"}, format="json")
        repository_id = imported.data["repository"]["id"]
        workflows = self.api.get(f"/api/workflows/?repository_id={repository_id}")
        self.assertEqual(workflows.data[0]["name"], "CI")
        dashboard = self.api.get(f"/api/dashboard/?repository_id={repository_id}&days=all")
        self.assertEqual(dashboard.data["workflow"]["name"], "CI")

    def test_repository_can_be_removed(self):
        imported = self.api.post("/api/repositories/import/", {"repository": "octo-org/web-app"}, format="json")
        response = self.api.delete(f"/api/repositories/{imported.data['repository']['id']}/")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(PipelineRun.objects.count(), 0)


class StageLogTests(TestCase):
    def setUp(self):
        cache.clear()
        self.api = APIClient()
        repository = Repository.objects.create(owner="octo-org", name="web-app", full_name="octo-org/web-app", source="github", github_id=1)
        workflow = Workflow.objects.create(repository=repository, name="CI", github_id=11)
        run = PipelineRun.objects.create(workflow=workflow, run_number=1, status="failure", created_at=NOW, github_id=5, jobs_synced_at=NOW)
        self.stage = PipelineStage.objects.create(run=run, name="Test", order=1, status="failure", github_id=77)

    def test_log_endpoint_returns_lines_around_the_first_error(self):
        log = "\n".join([f"2026-10-22T09:56:{i % 60:02d}.1234567Z line {i}" for i in range(200)]
                        + ["2026-10-22T09:57:00.0000000Z ##[error]AssertionError: 1 != 2", "2026-10-22T09:57:01.0000000Z cleanup"])
        with mock.patch("pipelines.views.GitHubClient") as client_class:
            client_class.return_value.get_job_log.return_value = log
            response = self.api.get(f"/api/stages/{self.stage.pk}/log/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["error_line_numbers"], [201])
        self.assertEqual(response.data["lines"][-2], "##[error]AssertionError: 1 != 2")
        self.assertEqual(response.data["first_line_number"], 141)

    def test_log_endpoint_explains_when_a_token_is_required(self):
        with self.settings(GITHUB_TOKEN=""):
            response = self.api.get(f"/api/stages/{self.stage.pk}/log/")
        self.assertEqual(response.status_code, 400)
        self.assertIn("GITHUB_TOKEN", response.data["detail"])

    def test_log_excerpt_without_errors_returns_the_tail(self):
        excerpt = log_excerpt("\n".join(f"line {i}" for i in range(500)))
        self.assertEqual(excerpt["lines"][-1], "line 499")
        self.assertEqual(len(excerpt["lines"]), 80)
        self.assertEqual(excerpt["error_line_numbers"], [])

    def test_github_status_endpoint_reports_token_and_quota(self):
        with mock.patch("pipelines.views.GitHubClient") as client_class, self.settings(GITHUB_TOKEN="ghp_example"):
            client_class.return_value.get_rate_limit.return_value = {"limit": 5000, "remaining": 4999, "reset_at": NOW}
            response = self.api.get("/api/github/status/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["token_configured"])
        self.assertEqual(response.data["rate_limit"]["remaining"], 4999)
        self.assertNotIn("ghp_example", response.content.decode())
        self.assertIn("csrftoken", response.cookies)


def http_error(url, code, headers=None, body=b'{"message": "error"}'):
    message = Message()
    for key, value in (headers or {}).items():
        message[key] = value
    return urllib.error.HTTPError(url, code, "error", message, io.BytesIO(body))


class FakeResponse(io.BytesIO):
    def __init__(self, body, headers=None):
        super().__init__(body)
        self.headers = Message()
        for key, value in (headers or {}).items():
            self.headers[key] = value

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class GitHubClientTests(TestCase):
    def client_with(self, responses, token="ghp_secret"):
        client = GitHubClient(token=token, api_url="https://api.github.com", timeout=5)
        opener = mock.Mock()
        opener.open.side_effect = responses
        client._opener = mock.Mock(return_value=opener)
        return client, opener

    def test_rate_limit_errors_include_reset_time(self):
        reset = int((NOW + timedelta(minutes=10)).timestamp())
        error = http_error("https://api.github.com/repos/a/b", 403, {"x-ratelimit-remaining": "0", "x-ratelimit-limit": "60", "x-ratelimit-reset": str(reset)})
        client, _ = self.client_with([error], token="")
        with self.assertRaises(GitHubRateLimited) as raised:
            client.get("/repos/a/b")
        self.assertEqual(int(raised.exception.reset_at.timestamp()), reset)
        self.assertIn("GITHUB_TOKEN", raised.exception.message)
        self.assertEqual(client.rate_limit["remaining"], 0)

    def test_not_found_and_other_errors(self):
        client, _ = self.client_with([http_error("u", 404), http_error("u", 500)])
        with self.assertRaises(GitHubNotFound):
            client.get_repository("a", "b")
        with self.assertRaises(GitHubError):
            client.get("/repos/a/b")

    def test_sends_token_and_follows_only_same_host_redirects(self):
        moved = http_error("https://api.github.com/repos/old/name", 301, {"Location": "https://api.github.com/repositories/1"})
        ok = FakeResponse(b'{"id": 1}', {"x-ratelimit-limit": "5000", "x-ratelimit-remaining": "4999", "x-ratelimit-reset": "0"})
        client, opener = self.client_with([moved, ok])
        self.assertEqual(client.get("/repos/old/name"), {"id": 1})
        second_request = opener.open.call_args_list[1].args[0]
        self.assertEqual(second_request.full_url, "https://api.github.com/repositories/1")
        self.assertEqual(second_request.get_header("Authorization"), "Bearer ghp_secret")

        evil = http_error("https://api.github.com/repos/a/b", 302, {"Location": "https://evil.example/steal"})
        client, opener = self.client_with([evil])
        with self.assertRaises(GitHubError):
            client.get("/repos/a/b")
        self.assertEqual(opener.open.call_count, 1)

    def test_truncated_responses_are_retried_once_then_reported(self):
        import http.client
        truncated = FakeResponse(b'{"id": 1}')
        truncated.read = mock.Mock(side_effect=http.client.IncompleteRead(b"{", 10))
        client, opener = self.client_with([truncated, FakeResponse(b'{"id": 1}')])
        self.assertEqual(client.get("/repos/a/b"), {"id": 1})
        self.assertEqual(opener.open.call_count, 2)

        broken = [FakeResponse(b""), FakeResponse(b"")]
        for response in broken:
            response.read = mock.Mock(side_effect=http.client.IncompleteRead(b"{", 10))
        client, opener = self.client_with(broken)
        with self.assertRaises(GitHubError) as raised:
            client.get("/repos/a/b")
        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(opener.open.call_count, 2)

    def test_job_log_download_does_not_send_the_token_to_the_storage_host(self):
        redirect = http_error("https://api.github.com/repos/a/b/actions/jobs/1/logs", 302, {"Location": "https://results.blob.example/log?sig=abc"})
        client, _ = self.client_with([redirect])
        with mock.patch("pipelines.github.urllib.request.urlopen", return_value=FakeResponse(b"line 1\nline 2")) as urlopen:
            self.assertEqual(client.get_job_log("a", "b", 1), "line 1\nline 2")
        storage_request = urlopen.call_args.args[0]
        self.assertEqual(storage_request.full_url, "https://results.blob.example/log?sig=abc")
        self.assertIsNone(storage_request.get_header("Authorization"))
