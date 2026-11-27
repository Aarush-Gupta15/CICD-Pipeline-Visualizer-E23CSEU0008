"""Minimal GitHub REST API client for reading GitHub Actions data.

Only the standard library is used. The optional token is read from settings
(``GITHUB_TOKEN``) and is only ever sent to the configured GitHub API host.
"""

import http.client
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from datetime import datetime, timezone as dt_timezone

from django.conf import settings

API_VERSION = "2022-11-28"
USER_AGENT = "cicd-pipeline-visualizer"
MAX_LOG_BYTES = 2 * 1024 * 1024  # keep at most the last 2 MB of a job log
# Network failures that are worth one retry: dropped/truncated responses, resets, timeouts.
TRANSIENT_ERRORS = (http.client.HTTPException, ConnectionError, TimeoutError)


class GitHubError(Exception):
    """A GitHub request failed. ``status_code`` is the HTTP status our API should return."""

    status_code = 502

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code


class GitHubNotFound(GitHubError):
    status_code = 404


class GitHubAuthError(GitHubError):
    status_code = 502  # the server's token was rejected upstream; not the dashboard user's fault


class GitHubRateLimited(GitHubError):
    status_code = 429

    def __init__(self, message, reset_at=None):
        super().__init__(message)
        self.reset_at = reset_at


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Stop urllib from following redirects so the token never reaches another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _reset_time(headers):
    value = headers.get("x-ratelimit-reset") if headers else None
    try:
        return datetime.fromtimestamp(int(value), tz=dt_timezone.utc)
    except (TypeError, ValueError):
        return None


class GitHubClient:
    def __init__(self, token=None, api_url=None, timeout=None):
        self.token = settings.GITHUB_TOKEN if token is None else token
        self.api_url = (api_url or settings.GITHUB_API_URL).rstrip("/")
        self.timeout = timeout or settings.GITHUB_TIMEOUT_SECONDS
        self.requests_made = 0
        self.rate_limit = None
        self._ssl_context = ssl.create_default_context()

    # ------------------------------------------------------------------ transport
    def _headers(self, accept="application/vnd.github+json"):
        headers = {"Accept": accept, "User-Agent": USER_AGENT, "X-GitHub-Api-Version": API_VERSION}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _url(self, path, params=None):
        url = f"{self.api_url}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        return url

    def _record_rate_limit(self, headers):
        if headers is None or headers.get("x-ratelimit-limit") is None:
            return
        try:
            self.rate_limit = {
                "limit": int(headers.get("x-ratelimit-limit")),
                "remaining": int(headers.get("x-ratelimit-remaining")),
                "reset_at": _reset_time(headers),
            }
        except (TypeError, ValueError):
            pass

    def _raise_for_http_error(self, error):
        headers = error.headers
        self._record_rate_limit(headers)
        try:
            body = json.loads(error.read().decode("utf-8") or "{}")
            detail = body.get("message", "") if isinstance(body, dict) else ""
        except (ValueError, UnicodeDecodeError, OSError):
            detail = ""
        code = error.code
        remaining = headers.get("x-ratelimit-remaining") if headers else None
        if code in (403, 429) and (remaining == "0" or (headers and headers.get("retry-after"))):
            reset_at = _reset_time(headers)
            hint = "" if self.token else " Set GITHUB_TOKEN to raise the limit from 60 to 5,000 requests per hour."
            when = f" It resets at {reset_at:%H:%M} UTC." if reset_at else ""
            raise GitHubRateLimited(f"GitHub API rate limit reached.{when}{hint}", reset_at=reset_at)
        if code == 401:
            raise GitHubAuthError("GitHub rejected the configured GITHUB_TOKEN (401 Bad credentials).")
        if code == 404:
            raise GitHubNotFound(detail or "Not found on GitHub.")
        if code == 403:
            raise GitHubError(f"GitHub refused the request (403): {detail or 'access denied'}", status_code=403)
        raise GitHubError(f"GitHub returned HTTP {code}: {detail or error.reason}")

    def _opener(self):
        return urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=self._ssl_context))

    def get(self, path, params=None):
        url = self._url(path, params)
        api_host = urllib.parse.urlparse(self.api_url).netloc
        redirects, retried = 0, False
        while True:
            request = urllib.request.Request(url, headers=self._headers())
            self.requests_made += 1
            try:
                with self._opener().open(request, timeout=self.timeout) as response:
                    self._record_rate_limit(response.headers)
                    payload = response.read().decode("utf-8")
                break
            except urllib.error.HTTPError as error:
                location = error.headers.get("Location") if error.code in (301, 302, 307, 308) else None
                target = urllib.parse.urlparse(urllib.parse.urljoin(url, location)) if location else None
                # Follow at most two same-host redirects (e.g. a renamed repository).
                if target and target.scheme == "https" and target.netloc == api_host and redirects < 2:
                    url, redirects = target.geturl(), redirects + 1
                    continue
                if 300 <= error.code < 400:
                    raise GitHubError("GitHub redirected to an unexpected location.") from error
                self._raise_for_http_error(error)
            except (urllib.error.URLError, OSError, http.client.HTTPException) as error:
                if isinstance(error, TRANSIENT_ERRORS) or isinstance(getattr(error, "reason", None), TRANSIENT_ERRORS):
                    if not retried:
                        retried = True
                        continue
                reason = getattr(error, "reason", None) or error.__class__.__name__
                raise GitHubError(f"Could not reach the GitHub API: {reason}", status_code=503) from error
        try:
            return json.loads(payload or "null")
        except ValueError as error:
            raise GitHubError("GitHub returned a response that is not valid JSON.") from error

    def _paginate(self, path, key, limit, params=None):
        items, page = [], 1
        per_page = min(100, max(1, limit))
        while len(items) < limit:
            data = self.get(path, {**(params or {}), "per_page": per_page, "page": page})
            batch = data.get(key, []) if isinstance(data, dict) else []
            items.extend(batch)
            total = data.get("total_count", 0) if isinstance(data, dict) else 0
            if len(batch) < per_page or len(items) >= total:
                break
            page += 1
        return items[:limit]

    # ------------------------------------------------------------------ endpoints
    def get_repository(self, owner, name):
        try:
            return self.get(f"/repos/{owner}/{name}")
        except GitHubNotFound as error:
            hint = "" if self.token else " If it is private, set GITHUB_TOKEN with read access to it."
            raise GitHubNotFound(f"Repository {owner}/{name} was not found on GitHub.{hint}") from error

    def list_workflows(self, owner, name):
        return self._paginate(f"/repos/{owner}/{name}/actions/workflows", "workflows", limit=300)

    def list_runs(self, owner, name, limit):
        # exclude_pull_requests keeps the payload small; the dashboard does not use that field.
        return self._paginate(f"/repos/{owner}/{name}/actions/runs", "workflow_runs", limit=limit, params={"exclude_pull_requests": "true"})

    def list_jobs(self, owner, name, run_id):
        return self._paginate(f"/repos/{owner}/{name}/actions/runs/{run_id}/jobs", "jobs", limit=300, params={"filter": "latest"})

    def list_annotations(self, owner, name, check_run_id):
        data = self.get(f"/repos/{owner}/{name}/check-runs/{check_run_id}/annotations", {"per_page": 50})
        return data if isinstance(data, list) else []

    def get_rate_limit(self):
        data = self.get("/rate_limit")
        core = (data or {}).get("resources", {}).get("core", {})
        reset = core.get("reset")
        return {
            "limit": core.get("limit"),
            "remaining": core.get("remaining"),
            "reset_at": datetime.fromtimestamp(reset, tz=dt_timezone.utc) if reset else None,
        }

    def get_job_log(self, owner, name, job_id):
        """Return the tail of a job's plain-text log. GitHub requires a token for this endpoint."""
        if not self.token:
            raise GitHubError("Job logs can only be downloaded when GITHUB_TOKEN is set (GitHub requires authentication).", status_code=400)
        request = urllib.request.Request(self._url(f"/repos/{owner}/{name}/actions/jobs/{job_id}/logs"), headers=self._headers())
        self.requests_made += 1
        location = None
        try:
            with self._opener().open(request, timeout=self.timeout) as response:
                return self._read_tail(response)
        except http.client.HTTPException as error:
            raise GitHubError(f"The job log download was interrupted ({error.__class__.__name__}). Try again.", status_code=503) from error
        except urllib.error.HTTPError as error:
            if error.code in (301, 302, 303, 307, 308):
                location = error.headers.get("Location")
            elif error.code == 410:
                raise GitHubNotFound("GitHub no longer has logs for this job (they expire after the retention period).") from error
            else:
                self._raise_for_http_error(error)
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise GitHubError(f"Could not reach the GitHub API: {getattr(error, 'reason', error)}", status_code=503) from error

        if not location or urllib.parse.urlparse(location).scheme != "https":
            raise GitHubError("GitHub did not return a download link for this job log.")
        # The signed download URL must be fetched *without* the Authorization header.
        log_request = urllib.request.Request(location, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(log_request, timeout=self.timeout, context=self._ssl_context) as response:
                return self._read_tail(response)
        except http.client.HTTPException as error:
            raise GitHubError(f"The job log download was interrupted ({error.__class__.__name__}). Try again.", status_code=503) from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise GitHubError(f"Could not download the job log: {getattr(error, 'reason', error)}", status_code=503) from error

    @staticmethod
    def _read_tail(response):
        chunks, kept = deque(), 0
        while True:
            chunk = response.read(64 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
            kept += len(chunk)
            while kept - len(chunks[0]) > MAX_LOG_BYTES:
                kept -= len(chunks.popleft())
        return b"".join(chunks).decode("utf-8", errors="replace")
