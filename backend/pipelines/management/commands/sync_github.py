from django.core.management.base import BaseCommand, CommandError

from pipelines.github import GitHubError
from pipelines.models import Repository
from pipelines.sync import InvalidRepository, parse_repository, sync_repository


class Command(BaseCommand):
    help = "Import GitHub Actions workflows, runs, and jobs for one or more repositories (owner/name or URL)."

    def add_arguments(self, parser):
        parser.add_argument("repositories", nargs="*", help="Repositories to sync, e.g. vitejs/vite")
        parser.add_argument("--all", action="store_true", help="Re-sync every repository previously imported from GitHub")

    def handle(self, *args, **options):
        targets = list(options["repositories"])
        if options["all"]:
            targets += list(Repository.objects.filter(source=Repository.Source.GITHUB).values_list("full_name", flat=True))
        if not targets:
            raise CommandError("Name at least one repository (owner/name) or pass --all.")
        failures = 0
        for target in targets:
            try:
                owner, name = parse_repository(target)
                result = sync_repository(owner, name)
            except (InvalidRepository, GitHubError) as error:
                failures += 1
                self.stderr.write(self.style.ERROR(f"{target}: {getattr(error, 'message', error)}"))
                continue
            remaining = (result.rate_limit or {}).get("remaining")
            self.stdout.write(self.style.SUCCESS(
                f"{result.repository.full_name}: {result.workflows} workflows, {result.runs} runs, "
                f"jobs loaded for {result.runs_with_jobs} runs ({result.requests_made} GitHub requests"
                f"{f', {remaining} left this hour' if remaining is not None else ''})."
            ))
            for warning in result.warnings:
                self.stdout.write(self.style.WARNING(f"  {warning}"))
        if failures:
            raise CommandError(f"{failures} repositor{'y' if failures == 1 else 'ies'} failed to sync.")
