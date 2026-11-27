import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from './api.js';

const statusLabel = { success: 'Passed', failure: 'Failed', running: 'Running', queued: 'Queued', cancelled: 'Cancelled', skipped: 'Skipped' };
const uiStatus = { success: 'success', failure: 'failed', running: 'running', queued: 'queued', cancelled: 'cancelled', skipped: 'skipped' };
const statusGlyph = { success: '✓', failure: '×', running: '↻', queued: '·', cancelled: '⊘', skipped: '–' };
const tableStatusClass = { success: 'table-passed', failure: 'table-failed', running: 'table-running', queued: 'table-running', cancelled: 'table-neutral', skipped: 'table-neutral' };
const rangeLabel = { '7': 'Last 7 days', '30': 'Last 30 days', all: 'All time' };
const triggerNames = { push: 'Push', pull_request: 'Pull request', manual: 'Manual', schedule: 'Schedule' };
const REPO_STORAGE_KEY = 'pulse.repositoryId';
// Auto-refresh while a run is in progress. Each refresh costs about 2 GitHub requests, so
// without a token (60 requests/hour) it refreshes far less often and pauses when quota is low.
const AUTO_REFRESH_MS = { token: 15000, noToken: 120000 };
const MIN_QUOTA_FOR_AUTO_REFRESH = 15;
const EXAMPLES = ['Aarush-Gupta15/CICD-Pipeline-Visualizer-E23CSEU0008', 'vitejs/vite', 'django/django'];

const formatDuration = (seconds = 0) => {
  const hours = Math.floor(seconds / 3600);
  const mins = Math.floor((seconds % 3600) / 60);
  const secs = seconds % 60;
  if (hours) return `${hours}h ${String(mins).padStart(2, '0')}m`;
  return mins ? `${mins}m ${String(secs).padStart(2, '0')}s` : `${secs}s`;
};

// A run duration of 0 means GitHub has not given usable timing yet (jobs not loaded).
const runDuration = (run) => (run?.duration_seconds ? formatDuration(run.duration_seconds) : '—');

const formatAxis = (seconds) => {
  if (seconds >= 3600) return `${+(seconds / 3600).toFixed(1)}h`;
  if (seconds >= 60) return `${+(seconds / 60).toFixed(seconds >= 600 ? 0 : 1)}m`;
  return `${Math.round(seconds)}s`;
};

const relativeTime = (value) => {
  if (!value) return '—';
  const seconds = Math.max(0, Math.floor((Date.now() - new Date(value).getTime()) / 1000));
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} hour${Math.floor(seconds / 3600) === 1 ? '' : 's'} ago`;
  return `${Math.floor(seconds / 86400)} day${Math.floor(seconds / 86400) === 1 ? '' : 's'} ago`;
};

const triggerLabel = (run) => {
  if (run.trigger !== 'other') return triggerNames[run.trigger] || run.trigger;
  const event = (run.event || 'other').replace(/_/g, ' ');
  return event.charAt(0).toUpperCase() + event.slice(1);
};

// Real job names vary, so pick an icon by keyword instead of exact stage names.
const stageIcon = (name = '') => {
  const value = name.toLowerCase();
  if (/docker|image|container/.test(value)) return '▣';
  if (/deploy|release|publish|pages/.test(value)) return '↗';
  if (/secur|scan|audit|codeql|trivy|lint|check/.test(value)) return '◇';
  if (/test|spec|e2e|verify/.test(value)) return '✓';
  if (/build|compile|bundle/.test(value)) return '⌘';
  return '◈';
};

const readStoredRepository = () => {
  try { return window.localStorage.getItem(REPO_STORAGE_KEY) || ''; } catch { return ''; }
};
const storeRepository = (id) => {
  try { window.localStorage.setItem(REPO_STORAGE_KEY, id); } catch { /* storage unavailable */ }
};

function Icon({ children, size = 18 }) {
  return <span className="icon" style={{ fontSize: size }} aria-hidden="true">{children}</span>;
}

function Sparkline({ values, className = '' }) {
  const points = values.length > 1 ? values : [values[0] ?? 0, values[0] ?? 0];
  const min = Math.min(...points);
  const span = Math.max(...points) - min || 1;
  const path = points.map((value, index) => `${index ? 'L' : 'M'}${(1 + (index * 78) / (points.length - 1)).toFixed(1)} ${(22 - ((value - min) / span) * 20).toFixed(1)}`).join(' ');
  return <div className={`sparkline ${className}`}><svg viewBox="0 0 80 24" aria-hidden="true"><path d={path} /></svg></div>;
}

// Scroll a log excerpt so its first error line is visible without moving the page.
const scrollToFirstError = (element) => {
  const errorLine = element?.querySelector('.log-error');
  if (errorLine) element.scrollTop = Math.max(0, errorLine.offsetTop - element.clientHeight / 2);
};

function StepList({ steps }) {
  if (!steps?.length) return <p className="steps-empty">GitHub did not report any steps for this job.</p>;
  return <ol className="step-list">{steps.map((step) => <li key={`${step.number}-${step.name}`} className={`step-row ${uiStatus[step.status] || 'queued'}`}><span className="step-status">{statusGlyph[step.status] || '·'}</span><span className="step-name">{step.name}</span><code>{formatDuration(step.duration_seconds)}</code></li>)}</ol>;
}

function App() {
  const [repositories, setRepositories] = useState([]);
  const [repositoryId, setRepositoryId] = useState('');
  const [githubStatus, setGithubStatus] = useState(null);
  const [workflows, setWorkflows] = useState([]);
  const [workflowsFor, setWorkflowsFor] = useState('');
  const [workflowId, setWorkflowId] = useState('');
  const [branch, setBranch] = useState('all');
  const [range, setRange] = useState('7');
  const [filter, setFilter] = useState('All runs');
  const [showAllRuns, setShowAllRuns] = useState(false);
  const [dashboard, setDashboard] = useState(null);
  const [selectedRunId, setSelectedRunId] = useState(null);
  const [selectedStageId, setSelectedStageId] = useState(null);
  const [runDetails, setRunDetails] = useState({});
  const [stageLogs, setStageLogs] = useState({});
  const [showDetails, setShowDetails] = useState(false);
  const [dataVersion, setDataVersion] = useState(0);
  const [loading, setLoading] = useState(true);
  const [reposLoaded, setReposLoaded] = useState(false);
  const [apiError, setApiError] = useState('');
  const [importValue, setImportValue] = useState('');
  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState(null);
  const [confirmRemove, setConfirmRemove] = useState(false);

  const [autoRefresh, setAutoRefresh] = useState(true);
  const quietReload = useRef(false);

  const reload = useCallback(() => setDataVersion((value) => value + 1), []);

  // Repositories and GitHub quota.
  useEffect(() => {
    const controller = new AbortController();
    (async () => {
      try {
        const payload = await api('/api/repositories/', { signal: controller.signal });
        setRepositories(payload);
        setApiError('');
        setRepositoryId((current) => {
          const ids = payload.map((repo) => String(repo.id));
          if (ids.includes(current)) return current;
          const stored = readStoredRepository();
          return ids.includes(stored) ? stored : (ids[0] || '');
        });
        if (!payload.length) setLoading(false);
      } catch (error) {
        if (!controller.signal.aborted) { setApiError(error.message); setLoading(false); }
      } finally {
        if (!controller.signal.aborted) setReposLoaded(true);
      }
      try {
        setGithubStatus(await api('/api/github/status/', { signal: controller.signal }));
      } catch { /* status is informational only */ }
    })();
    return () => controller.abort();
  }, [dataVersion]);

  // Workflows of the selected repository.
  useEffect(() => {
    if (!repositoryId) return undefined;
    storeRepository(repositoryId);
    const controller = new AbortController();
    (async () => {
      try {
        const payload = await api(`/api/workflows/?repository_id=${repositoryId}`, { signal: controller.signal });
        setWorkflows(payload);
        setWorkflowId((current) => (payload.some((workflow) => String(workflow.id) === current) ? current : (payload[0] ? String(payload[0].id) : '')));
        setWorkflowsFor(repositoryId);
      } catch (error) {
        if (!controller.signal.aborted) { setApiError(error.message); setLoading(false); }
      }
    })();
    return () => controller.abort();
  }, [repositoryId, dataVersion]);

  // Dashboard for the selected workflow.
  useEffect(() => {
    if (!repositoryId || workflowsFor !== repositoryId) return undefined;
    const controller = new AbortController();
    const params = new URLSearchParams({ repository_id: repositoryId, days: range, limit: showAllRuns ? '100' : '10' });
    if (workflowId) params.set('workflow_id', workflowId);
    if (branch !== 'all') params.set('branch', branch);
    (async () => {
      if (!quietReload.current) setLoading(true);
      quietReload.current = false;
      try {
        const payload = await api(`/api/dashboard/?${params}`, { signal: controller.signal });
        setDashboard(payload);
        setApiError('');
        setSelectedRunId((current) => {
          const stillVisible = payload.recent_runs?.some((run) => String(run.id) === String(current));
          return stillVisible ? current : (payload.latest_run ? String(payload.latest_run.id) : null);
        });
      } catch (error) {
        if (!controller.signal.aborted) setApiError(error.message);
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    })();
    return () => controller.abort();
  }, [repositoryId, workflowsFor, workflowId, branch, range, showAllRuns, dataVersion]);

  useEffect(() => {
    if (!showDetails) return undefined;
    const closeOnEscape = (event) => { if (event.key === 'Escape') setShowDetails(false); };
    window.addEventListener('keydown', closeOnEscape);
    return () => window.removeEventListener('keydown', closeOnEscape);
  }, [showDetails]);

  const repository = dashboard?.repository || repositories.find((repo) => String(repo.id) === repositoryId) || null;
  const isSample = repository?.source === 'sample';
  const isLive = repository?.source === 'github';
  const recentRuns = dashboard?.recent_runs || [];
  const shown = recentRuns.filter((run) => filter === 'All runs' || statusLabel[run.status] === filter);
  const metrics = dashboard?.metrics || {};
  const executionTrend = dashboard?.execution_trend || [];
  const latestRun = dashboard?.latest_run;
  const listedRun = recentRuns.find((run) => String(run.id) === String(selectedRunId)) || latestRun;
  const detail = listedRun ? runDetails[listedRun.id] : null;
  const selectedRun = detail?.data || listedRun;
  const stages = selectedRun?.stages || [];
  const failedStage = stages.find((stage) => stage.status === 'failure');
  const selectedStage = stages.find((stage) => stage.id === selectedStageId) || null;
  const failedCount = stages.filter((stage) => stage.status === 'failure').length;
  const failureText = failedStage?.failure_message
    ? `${failedStage.failure_message}${failedCount > 1 ? ` (${failedCount - 1} more failed job${failedCount > 2 ? 's' : ''}.)` : ''}`
    : selectedRun?.failure_summary || 'GitHub did not report failure details for this run.';
  const calloutTitle = !selectedRun ? 'No run data yet'
    : selectedRun.status === 'failure' ? `${failedStage?.name || 'Pipeline'} failed`
    : ['running', 'queued'].includes(selectedRun.status) ? `Run ${selectedRun.status === 'running' ? 'in progress' : 'queued'}`
    : selectedRun.status === 'cancelled' ? 'Run was cancelled'
    : selectedRun.status === 'skipped' ? 'Run was skipped' : 'No pipeline failure';
  const calloutText = selectedRun?.status === 'failure' ? failureText
    : ['running', 'queued'].includes(selectedRun?.status) ? (isLive ? 'Use “Sync from GitHub” to fetch the latest job status.' : 'This run has not finished.')
    : 'Failure details will appear here when a run fails.';
  const branches = dashboard?.branches || [];

  // GitHub runs beyond the most recent few load their jobs the first time they are opened.
  useEffect(() => {
    if (!listedRun || listedRun.jobs_synced !== false || runDetails[listedRun.id]) return;
    const id = listedRun.id;
    setRunDetails((current) => ({ ...current, [id]: { loading: true } }));
    api(`/api/runs/${id}/`)
      .then((data) => setRunDetails((current) => ({ ...current, [id]: { data, error: data.jobs_error || '' } })))
      .catch((error) => setRunDetails((current) => ({ ...current, [id]: { error: error.message } })));
  }, [listedRun, runDetails]);

  useEffect(() => {
    setSelectedStageId(failedStage ? failedStage.id : null);
  }, [selectedRun?.id, failedStage?.id]);

  const trendStats = useMemo(() => {
    let passed = 0; let completed = 0; let failed = 0;
    const successSeries = []; const failureSeries = []; const countSeries = [];
    executionTrend.forEach((run, index) => {
      if (['success', 'failure', 'cancelled'].includes(run.status)) completed += 1;
      if (run.status === 'success') passed += 1;
      if (run.status === 'failure') failed += 1;
      successSeries.push(completed ? passed / completed : 0);
      failureSeries.push(failed);
      countSeries.push(index + 1);
    });
    return { successSeries, failureSeries, countSeries, durationSeries: executionTrend.map((run) => run.duration_seconds) };
  }, [executionTrend]);

  const maxDuration = Math.max(...executionTrend.map((run) => run.duration_seconds), 1);
  const bars = executionTrend.map((run) => ({ ...run, height: Math.max(4, Math.round((run.duration_seconds / maxDuration) * 100)) }));
  const successRate = Number(metrics.success_rate || 0);
  const averageSeconds = metrics.average_duration_seconds || 0;
  const averageDuration = formatDuration(averageSeconds);
  const averageTop = `${Math.min(100, Math.max(0, 100 - (averageSeconds / maxDuration) * 100))}%`;
  const rate = githubStatus?.rate_limit;

  const resetRunCaches = () => { setRunDetails({}); setStageLogs({}); };

  const activeRun = isLive ? recentRuns.find((run) => ['queued', 'running'].includes(run.status)) : null;
  const refreshEvery = githubStatus?.token_configured ? AUTO_REFRESH_MS.token : AUTO_REFRESH_MS.noToken;
  const quotaLow = rate && rate.remaining < MIN_QUOTA_FOR_AUTO_REFRESH;
  const autoRefreshing = Boolean(activeRun && autoRefresh && !quotaLow && !apiError);

  useEffect(() => {
    if (!autoRefreshing || busy || !repository) return undefined;
    const timer = setTimeout(async () => {
      try {
        await api(`/api/repositories/${repository.id}/sync/?quick=1`, { method: 'POST' });
      } catch (error) {
        setNotice({ kind: 'warning', title: 'Auto-refresh paused', text: describeError(error) });
        setAutoRefresh(false);
        return;
      }
      quietReload.current = true;
      setRunDetails({});
      reload();
    }, refreshEvery);
    return () => clearTimeout(timer);
  }, [autoRefreshing, busy, repository?.id, refreshEvery, dataVersion]);

  const selectRepository = (id) => {
    setRepositoryId(String(id));
    setWorkflowId('');
    setBranch('all');
    setSelectedRunId(null);
    setConfirmRemove(false);
    resetRunCaches();
  };

  const describeError = (error) => {
    const resetAt = error.payload?.rate_limit_reset_at;
    return resetAt ? `${error.message.replace(/ It resets at .*? UTC\./, '')} Try again after ${new Date(resetAt).toLocaleTimeString()}.` : error.message;
  };

  const importRepository = async (event, value = importValue) => {
    event?.preventDefault();
    if (!value.trim() || busy) return;
    setBusy('import');
    setNotice({ kind: 'info', title: 'Importing from GitHub…', text: `Fetching workflows, runs and jobs for ${value.trim()}.` });
    try {
      const result = await api('/api/repositories/import/', { method: 'POST', body: { repository: value.trim() } });
      setImportValue('');
      const summary = `${result.workflows} workflow${result.workflows === 1 ? '' : 's'}, ${result.runs} run${result.runs === 1 ? '' : 's'}; job details loaded for ${result.runs_with_jobs}.`;
      setNotice({ kind: result.warnings.length ? 'warning' : 'success', title: `Imported ${result.repository.full_name}`, text: [summary, ...result.warnings].join(' ') });
      selectRepository(result.repository.id);
      reload();
    } catch (error) {
      setNotice({ kind: 'error', title: 'Import failed', text: describeError(error) });
    } finally {
      setBusy('');
    }
  };

  const refreshData = async () => {
    if (!isLive) { resetRunCaches(); reload(); return; }
    setBusy('sync');
    try {
      const result = await api(`/api/repositories/${repository.id}/sync/`, { method: 'POST' });
      setNotice(result.warnings.length ? { kind: 'warning', title: 'Synced with warnings', text: result.warnings.join(' ') } : null);
    } catch (error) {
      setNotice({ kind: 'error', title: 'Sync failed', text: `${describeError(error)} Showing the data from the last successful sync.` });
    } finally {
      resetRunCaches();
      reload();
      setBusy('');
    }
  };

  const removeRepository = async () => {
    if (!confirmRemove) { setConfirmRemove(true); return; }
    setBusy('remove');
    try {
      await api(`/api/repositories/${repository.id}/`, { method: 'DELETE' });
      setNotice({ kind: 'success', title: `Removed ${repository.full_name}`, text: 'Its stored runs were deleted from this dashboard. Nothing changed on GitHub.' });
      setRepositoryId('');
      setDashboard(null);
      setWorkflows([]);
      setWorkflowsFor('');
      reload();
    } catch (error) {
      setNotice({ kind: 'error', title: 'Could not remove repository', text: error.message });
    } finally {
      setConfirmRemove(false);
      setBusy('');
    }
  };

  const loadStageLog = async (stage) => {
    setStageLogs((current) => ({ ...current, [stage.id]: { loading: true } }));
    try {
      const data = await api(`/api/stages/${stage.id}/log/`);
      setStageLogs((current) => ({ ...current, [stage.id]: { data } }));
    } catch (error) {
      setStageLogs((current) => ({ ...current, [stage.id]: { error: describeError(error) } }));
    }
  };

  const changeWorkflow = (event) => {
    setWorkflowId(event.target.value);
    setBranch('all');
    setSelectedRunId(null);
  };

  const syncedLabel = isLive ? `Synced ${relativeTime(repository?.last_synced_at)}` : isSample ? 'Sample data · not from GitHub' : '';
  const noRepositories = reposLoaded && !apiError && repositories.length === 0;
  const noWorkflows = !loading && !apiError && repositoryId && workflowsFor === repositoryId && workflows.length === 0;

  const importForm = (compact) => <form className={`import-form ${compact ? 'compact' : ''}`} onSubmit={importRepository}>
    <label className="sr-only" htmlFor={compact ? 'import-top' : 'import-main'}>GitHub repository</label>
    <span className="import-icon" aria-hidden="true">⌕</span>
    <input id={compact ? 'import-top' : 'import-main'} value={importValue} onChange={(event) => setImportValue(event.target.value)} placeholder="owner/repo or github.com URL" autoComplete="off" spellCheck="false" disabled={busy === 'import'} />
    <button className="btn btn-primary" type="submit" disabled={!importValue.trim() || Boolean(busy)}>{busy === 'import' ? 'Importing…' : 'Import'}</button>
  </form>;

  return <div className="app-shell" id="overview">
    <aside className="sidebar">
      <div className="brand"><div className="brand-mark"><span></span><span></span><span></span></div><span>pulse<span className="brand-dot">.</span></span></div>
      <div className="workspace"><div className="workspace-avatar">A</div><div><strong>Aarush Gupta</strong><small>Local workspace</small></div></div>
      <div className="side-label">WORKSPACE</div>
      <nav>
        <a className="nav-item active" href="#overview"><Icon>▦</Icon>Overview</a>
        <a className="nav-item" href="#workflow-select"><Icon>⌁</Icon>Workflows<span className="nav-count">{workflows.length}</span></a>
        <a className="nav-item" href="#run-history"><Icon>◷</Icon>Run history</a>
        <a className="nav-item" href="#analytics"><Icon>◈</Icon>Analytics</a>
      </nav>
      <div className="side-label repo-label">REPOSITORY<span className="nav-count">{repositories.length}</span></div>
      <label className="repo-mini repo-picker">
        <div className="repo-avatar">◉</div>
        <div className="repo-picker-text"><strong>{repository?.name || 'No repository'}</strong><small>{repository ? `${repository.owner} · ${isSample ? 'sample' : 'GitHub'}` : 'Import one to start'}</small></div>
        <span className="chevron">⌄</span>
        <select aria-label="Select repository" value={repositoryId} onChange={(event) => selectRepository(event.target.value)} disabled={!repositories.length}>
          {repositories.map((repo) => <option key={repo.id} value={repo.id}>{repo.full_name}{repo.source === 'sample' ? ' (sample)' : ''}</option>)}
        </select>
      </label>
      {repository && <button className={`repo-remove ${confirmRemove ? 'armed' : ''}`} onClick={removeRepository} onBlur={() => setConfirmRemove(false)} disabled={Boolean(busy)}>{confirmRemove ? 'Click again to remove' : 'Remove from dashboard'}</button>}
      <div className="side-bottom">
        <div className="connection github-quota" title={githubStatus?.error || ''}><span className={`live-dot ${githubStatus?.token_configured ? '' : 'warn-dot'}`}></span><span>{githubStatus ? (githubStatus.token_configured ? 'GitHub token set' : 'No GitHub token') : 'GitHub status…'}{rate ? ` · ${rate.remaining}/${rate.limit} left` : ''}</span></div>
        <div className="connection"><span className={`live-dot ${apiError ? 'offline-dot' : ''}`}></span><span>{apiError ? 'Backend disconnected' : loading ? 'Connecting to API…' : 'Django API connected'}</span></div>
      </div>
    </aside>

    <main className="main-area">
      <header className="topbar"><div className="breadcrumbs"><span>Repositories</span><b>/</b><strong>{repository?.name || '—'}</strong><b>/</b><strong>Overview</strong></div><div className="top-actions">{importForm(true)}</div></header>
      <div className="content">
        {apiError && <div className="api-alert"><strong>Backend unavailable</strong><span>{apiError}. Start Django on port 8000, then retry.</span><button className="alert-refresh" onClick={reload}>Retry</button></div>}
        {notice && <div className={`notice notice-${notice.kind}`} role={notice.kind === 'error' ? 'alert' : 'status'}><strong>{notice.title}</strong><span>{notice.text}</span>{notice.kind !== 'info' && <button className="notice-close" onClick={() => setNotice(null)} aria-label="Dismiss message">×</button>}</div>}
        {isSample && <div className="notice notice-sample"><strong>Sample data</strong><span>{repository.full_name} is a fictional repository created by <code>seed_demo</code>. Import a GitHub repository above to see real workflow runs.</span></div>}
        {isLive && repository.sync_warning && !notice && <div className="notice notice-warning"><strong>Last sync warning</strong><span>{repository.sync_warning}</span></div>}

        {noRepositories ? <section className="panel onboarding">
          <div className="section-kicker">GET STARTED</div>
          <h1>Visualize any GitHub Actions pipeline</h1>
          <p>Enter a public repository (or a private one when the backend has a <code>GITHUB_TOKEN</code>). Its workflows, recent runs, jobs and steps are imported from the GitHub API.</p>
          {importForm(false)}
          <div className="examples"><span>Try:</span>{EXAMPLES.map((example) => <button key={example} className="filter-chip" onClick={(event) => importRepository(event, example)} disabled={Boolean(busy)}>{example}</button>)}</div>
          <p className="onboarding-foot">Offline? <code>python manage.py seed_demo</code> adds a clearly labelled sample repository instead.</p>
        </section> : <>
        <div className="page-heading"><div><div className="eyebrow"><span className="repo-symbol">◉</span> {repository?.owner?.toUpperCase() || 'REPOSITORY'} <span className="slash">/</span> {repository?.name?.toUpperCase() || '—'} {repository && <span className="visibility">{repository.visibility?.toUpperCase()}</span>}{isLive && <span className="source-badge live">LIVE · GITHUB ACTIONS</span>}{isSample && <span className="source-badge sample">SAMPLE DATA</span>}</div><h1>Pipeline overview</h1><p className="subtitle">{repository?.description || 'A clear view of your delivery health and recent activity.'}</p></div><div className="heading-actions">{repository?.html_url && <a className="btn btn-secondary" href={dashboard?.workflow?.html_url || repository.html_url} target="_blank" rel="noreferrer"><Icon>⌘</Icon> View on GitHub <span className="external">↗</span></a>}<button className="btn btn-primary" onClick={refreshData} disabled={loading || Boolean(busy) || !repository} title={isLive ? 'Fetch the latest runs from GitHub' : 'Reload from the API'}><Icon>↻</Icon> {busy === 'sync' ? 'Syncing…' : isLive ? 'Sync from GitHub' : 'Refresh data'}</button></div></div>

        <div className="selectors">
          <label className="selector" id="workflow-select"><span className="selector-label">WORKFLOW</span><span className="selector-value"><span className="workflow-icon">ϟ</span><select aria-label="Select workflow" value={workflowId} onChange={changeWorkflow} disabled={!workflows.length}>{workflows.map((workflow) => <option key={workflow.id} value={workflow.id}>{workflow.name}{workflow.run_count === 0 ? ' (no runs)' : ''}</option>)}</select></span><span className="chevron">⌄</span></label>
          <span className="selector-divider"></span>
          <label className="selector"><span className="selector-label">BRANCH</span><span className="selector-value"><span className="branch-icon">⑂</span><select aria-label="Filter by branch" value={branch} onChange={(event) => setBranch(event.target.value)}><option value="all">All branches</option>{branches.map((name) => <option key={name} value={name}>{name}</option>)}</select></span><span className="chevron">⌄</span></label>
          <div className="updated">{loading ? 'Loading…' : apiError ? 'API unavailable' : <><span className={`live-dot ${isSample ? 'warn-dot' : ''}`}></span> {syncedLabel}{activeRun && <> · {autoRefreshing ? `auto-refresh every ${refreshEvery / 1000}s while #${activeRun.run_number} runs` : quotaLow ? 'auto-refresh paused (GitHub quota low)' : 'auto-refresh off'} <button className="auto-toggle" onClick={() => setAutoRefresh((value) => !value)} disabled={quotaLow}>{autoRefresh ? 'Pause' : 'Resume'}</button></>}</>}</div>
        </div>

        {noWorkflows && <div className="panel empty-panel"><strong>No GitHub Actions workflows found</strong><span>{repository?.full_name} has no workflow files under <code>.github/workflows</code>, or Actions is disabled for it.</span></div>}

        <section className="kpi-grid">
          <article className="kpi-card"><div className="kpi-top"><span>Total runs</span><span className="kpi-icon blue">▤</span></div><div className="kpi-value">{metrics.total_runs ?? 0}</div><div className="kpi-foot"><span className="trend-up">{rangeLabel[range]}</span><span>{branch === 'all' ? 'all branches' : branch}</span><Sparkline values={trendStats.countSeries} /></div></article>
          <article className="kpi-card"><div className="kpi-top"><span>Success rate</span><span className="kpi-icon green">↗</span></div><div className="kpi-value">{successRate}<span className="unit">%</span></div><div className="kpi-foot"><span className="trend-up">{successRate}%</span><span>of completed runs</span><Sparkline values={trendStats.successSeries} className="green-line" /></div></article>
          <article className="kpi-card"><div className="kpi-top"><span>Average duration</span><span className="kpi-icon violet">◷</span></div><div className="kpi-value">{averageDuration}</div><div className="kpi-foot"><span className="trend-good">{averageDuration}</span><span>mean completed run</span><Sparkline values={trendStats.durationSeries} className="violet-line" /></div></article>
          <article className="kpi-card"><div className="kpi-top"><span>Failed runs</span><span className="kpi-icon red">!</span></div><div className="kpi-value">{metrics.failed_runs ?? 0}</div><div className="kpi-foot"><span className="trend-down">{metrics.failed_runs ?? 0}</span><span>failed workflow runs</span><Sparkline values={trendStats.failureSeries} className="red-line" /></div></article>
        </section>

        <section className="panel pipeline-panel"><div className="section-head"><div><div className="section-kicker">{selectedRun && latestRun && selectedRun.id !== latestRun.id ? 'SELECTED EXECUTION' : 'LATEST EXECUTION'}</div><h2>Pipeline run <span className="muted-id">{selectedRun ? `#${selectedRun.run_number}` : '—'}{selectedRun?.run_attempt > 1 ? ` · attempt ${selectedRun.run_attempt}` : ''}</span>{selectedRun && <span className={`status-pill ${selectedRun.status === 'failure' ? 'failed-pill' : ['running', 'queued'].includes(selectedRun.status) ? 'running-pill' : ['cancelled', 'skipped'].includes(selectedRun.status) ? 'muted-pill' : 'status-neutral'}`}><i></i> {statusLabel[selectedRun.status] || selectedRun.status}</span>}</h2></div><button className="text-link" onClick={() => setShowDetails(true)} disabled={!selectedRun}>Full run details <span>↗</span></button></div>
          <div className="run-meta"><span><Icon>⑂</Icon> {selectedRun?.branch || '—'}</span><span className="meta-commit"><Icon>⌘</Icon> <code>{selectedRun?.commit_sha?.slice(0, 7) || '—'}</code> {selectedRun?.commit_message || 'No commit message'}</span><span><Icon>♧</Icon> {selectedRun?.actor || 'Unknown actor'}</span><span><Icon>ϟ</Icon> {selectedRun ? triggerLabel(selectedRun) : '—'}</span><span><Icon>◷</Icon> {selectedRun?.created_at ? new Date(selectedRun.created_at).toLocaleString() : '—'}</span><span className="meta-duration"><Icon>◷</Icon> {runDuration(selectedRun)}</span></div>
          {detail?.loading && <div className="flow-message">Loading jobs for run #{selectedRun?.run_number} from GitHub…</div>}
          {detail?.error && <div className="flow-message flow-error">Could not load jobs: {detail.error}</div>}
          {selectedRun && !detail?.loading && stages.length === 0 && !detail?.error && <div className="flow-message">{['queued', 'running'].includes(selectedRun.status) ? 'Jobs have not started yet. Sync again to update.' : 'GitHub reported no jobs for this run.'}</div>}
          {stages.length > 0 && <div className={`pipeline-flow ${stages.length > 5 ? 'many' : ''}`}>{stages.map((stage, index) => <div className={`stage-wrap ${index === stages.length - 1 ? 'last' : ''}`} key={stage.id}><button className={`stage-node ${uiStatus[stage.status] || 'queued'} ${selectedStageId === stage.id ? 'chosen' : ''}`} onClick={() => setSelectedStageId(selectedStageId === stage.id ? null : stage.id)} aria-pressed={selectedStageId === stage.id} title={stage.name}><div className="stage-node-top"><span className="stage-glyph">{stageIcon(stage.name)}</span><span className="stage-check">{statusGlyph[stage.status] || '·'}</span></div><strong>{stage.name}</strong><small>{stage.detail}</small><div className="stage-time">◷ <span>{formatDuration(stage.duration_seconds)}</span></div></button>{index < stages.length - 1 && <div className={`flow-line ${stage.status === 'success' ? 'done' : ''}`}><span></span></div>}</div>)}</div>}
          {selectedStage && <div className="stage-steps"><div className="stage-steps-head"><strong>{selectedStage.name}</strong><span>{statusLabel[selectedStage.status] || selectedStage.status} · {formatDuration(selectedStage.duration_seconds)}</span>{selectedStage.logs_url && <a className="text-link" href={selectedStage.logs_url} target="_blank" rel="noreferrer">Open job on GitHub ↗</a>}</div>{selectedStage.failure_message && <p className="stage-failure">{selectedStage.failure_message}</p>}{isLive ? <StepList steps={selectedStage.steps} /> : <p className="steps-empty">Step-level data is only available for repositories imported from GitHub.</p>}</div>}
          <div className={`failure-callout ${selectedRun?.status === 'failure' ? '' : ['running', 'queued'].includes(selectedRun?.status) ? 'running-callout' : ['cancelled', 'skipped'].includes(selectedRun?.status) ? 'muted-callout' : 'success-callout'}`}><div className="failure-icon">{selectedRun?.status === 'failure' ? '!' : statusGlyph[selectedRun?.status] || '✓'}</div><div className="failure-copy"><strong>{calloutTitle}</strong><span>{calloutText}</span></div><div className="failure-error"><span>{selectedRun?.status === 'failure' ? 'FAILURE DETAIL' : 'LATEST STATUS'}</span><code>{selectedRun?.status ? statusLabel[selectedRun.status] || selectedRun.status : 'Waiting for data'}</code></div>{selectedRun?.logs_url && <a className="btn btn-log" href={selectedRun.logs_url} target="_blank" rel="noreferrer">View on GitHub <span>↗</span></a>}</div>
        </section>

        <div className="lower-grid">
          <section className="panel history-panel" id="run-history"><div className="section-head compact"><div><div className="section-kicker">ACTIVITY</div><h2>{showAllRuns ? 'Run history' : 'Recent runs'}</h2></div><button className="text-link" onClick={() => setShowAllRuns((value) => !value)}>{showAllRuns ? 'Show recent' : 'View all'} <span>{showAllRuns ? '↩' : '→'}</span></button></div>
            <div className="filter-row">{['All runs', 'Passed', 'Failed'].map((value) => <button key={value} className={`filter-chip ${filter === value ? 'selected' : ''}`} onClick={() => setFilter(value)}>{value}{value === 'All runs' && <span> {recentRuns.length}</span>}</button>)}<label className="more-filter"><span className="sr-only">Filter run history by date</span><select value={range} onChange={(event) => setRange(event.target.value)}>{Object.entries(rangeLabel).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select><span aria-hidden="true">⌄</span></label></div>
            <div className="table-wrap"><table><thead><tr><th>RUN</th><th>COMMIT</th><th>STATUS</th><th>DURATION</th><th>TRIGGER</th><th>WHEN</th></tr></thead><tbody>{shown.map((run) => <tr key={run.id} className={String(selectedRunId) === String(run.id) ? 'row-selected' : ''} onClick={() => setSelectedRunId(String(run.id))} onKeyDown={(event) => { if (event.key === 'Enter') setSelectedRunId(String(run.id)); }} tabIndex="0"><td><strong>#{run.run_number}</strong><small>{run.commit_message}</small></td><td><code>{run.commit_sha?.slice(0, 7) || '—'}</code><small className="branch-cell">⑂ {run.branch || '—'}</small></td><td><span className={`table-status ${tableStatusClass[run.status] || 'table-neutral'}`}><i></i>{statusLabel[run.status] || run.status}</span></td><td>{runDuration(run)}</td><td>{triggerLabel(run)}</td><td className="when-cell">{relativeTime(run.created_at)}</td></tr>)}</tbody></table>{shown.length === 0 && <div className="empty-state">{range === 'all' ? `No ${filter === 'All runs' ? 'runs' : filter.toLowerCase() + ' runs'} recorded for this workflow.` : `No ${filter === 'All runs' ? 'runs' : filter.toLowerCase() + ' runs'} in this time range. Try “All time”.`}</div>}</div>
          </section>
          <section className="panel trend-panel" id="analytics"><div className="section-head compact"><div><div className="section-kicker">PERFORMANCE</div><h2>Execution time</h2></div><span className="range-display">{rangeLabel[range]}</span></div><div className="chart-legend"><span><i className="legend-dot"></i> Duration</span><span><i className="legend-dot legend-failed"></i> Failed</span><span><i className="legend-dash"></i> Average <b>{averageDuration}</b></span></div><div className="chart"><div className="y-labels"><span>{formatAxis(maxDuration)}</span><span>{formatAxis((maxDuration * 2) / 3)}</span><span>{formatAxis(maxDuration / 3)}</span><span>0</span></div><div className="plot"><div className="grid-line l1"></div><div className="grid-line l2"></div><div className="grid-line l3"></div>{bars.length > 0 && <div className="avg-line" style={{ top: averageTop }}><span>{averageDuration}</span></div>}<div className="bars">{bars.map((run, index) => <button className={`bar ${run.status === 'failure' ? 'bar-failed' : ['running', 'queued'].includes(run.status) ? 'bar-running' : ''} ${String(run.id) === String(selectedRun?.id) ? 'bar-current' : ''}`} key={run.id ?? `${run.run_number}-${index}`} style={{ height: `${run.height}%` }} onClick={() => setSelectedRunId(String(run.id))} aria-label={`Run #${run.run_number}: ${runDuration(run)}`}><span className="bar-tooltip">#{run.run_number} · {runDuration(run)}</span></button>)}</div><div className="x-labels"><span>{bars.length ? `#${bars[0].run_number}` : '—'}</span><span>{bars.length > 3 ? `#${bars[Math.floor((bars.length - 1) / 3)].run_number}` : ''}</span><span>{bars.length > 3 ? `#${bars[Math.floor(2 * (bars.length - 1) / 3)].run_number}` : ''}</span><span>{bars.length > 1 ? `#${bars[bars.length - 1].run_number}` : ''}</span></div></div></div><div className="chart-foot"><span><i className="tiny-dot"></i> {bars.length} workflow runs</span><span className={isSample ? 'chart-sample' : 'chart-improve'}>{loading ? 'Loading' : isSample ? 'Sample data' : 'GitHub Actions data'}</span></div></section>
        </div>
        </>}
        <footer><span>Pulse <b>·</b> CI/CD Pipeline Visualizer</span><span>{githubStatus && !githubStatus.token_configured ? 'Public repositories only · set GITHUB_TOKEN for private repos and logs' : 'Django REST API'} <i className={`live-dot ${apiError ? 'offline-dot' : ''}`}></i></span></footer>
      </div>
    </main>

    {showDetails && selectedRun && <div className="modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) setShowDetails(false); }}><section className="run-modal" role="dialog" aria-modal="true" aria-labelledby="run-modal-title"><div className="modal-heading"><div><div className="section-kicker">RUN DETAILS{isSample ? ' · SAMPLE DATA' : ''}</div><h2 id="run-modal-title">#{selectedRun.run_number} · {selectedRun.commit_message || 'Pipeline run'}</h2></div><button className="modal-close" onClick={() => setShowDetails(false)} aria-label="Close run details">×</button></div><div className="modal-meta"><span><b>Status</b><span className={`table-status ${tableStatusClass[selectedRun.status] || 'table-neutral'}`}>{statusLabel[selectedRun.status] || selectedRun.status}</span></span><span><b>Branch</b>{selectedRun.branch || '—'}</span><span><b>Commit</b><code>{selectedRun.commit_sha || '—'}</code></span><span><b>Triggered by</b>{selectedRun.actor || 'Unknown'} · {triggerLabel(selectedRun)}</span><span><b>Started</b>{selectedRun.created_at ? new Date(selectedRun.created_at).toLocaleString() : '—'}</span><span><b>Duration</b>{runDuration(selectedRun)}</span></div><h3 className="modal-subhead">Jobs ({stages.length})</h3><div className="modal-stage-list">{stages.map((stage) => { const log = stageLogs[stage.id]; return <details className="modal-stage-block" key={stage.id} open={stage.status === 'failure'}><summary className="modal-stage"><span className={`modal-stage-status ${uiStatus[stage.status] || 'queued'}`}>{statusGlyph[stage.status] || '·'}</span><div><strong>{stage.name}</strong><small>{stage.detail}{stage.failure_message ? ` · ${stage.failure_message}` : ''}</small></div><code>{formatDuration(stage.duration_seconds)}</code></summary><div className="modal-stage-body">{isLive && <StepList steps={stage.steps} />}<div className="modal-stage-actions">{stage.logs_url && <a className="text-link" href={stage.logs_url} target="_blank" rel="noreferrer">Open job on GitHub ↗</a>}{isLive && stage.status === 'failure' && (githubStatus?.token_configured ? <button className="text-link" onClick={() => loadStageLog(stage)} disabled={log?.loading}>{log?.loading ? 'Loading log…' : log?.data ? 'Reload log excerpt' : 'Show log excerpt'}</button> : <span className="hint">Set GITHUB_TOKEN to view log excerpts here.</span>)}</div>{log?.error && <p className="stage-failure">{log.error}</p>}{log?.data && <pre ref={scrollToFirstError} className="log-excerpt" aria-label={`Log excerpt for ${stage.name}`}>{log.data.lines.map((line, index) => { const number = log.data.first_line_number + index; return <span key={number} className={log.data.error_line_numbers.includes(number) ? 'log-error' : ''}><i>{number}</i>{line}{'\n'}</span>; })}</pre>}</div></details>; })}</div>{selectedRun.failure_summary && <div className="modal-failure"><strong>Failure summary</strong><span>{selectedRun.failure_summary}</span></div>}{selectedRun.logs_url && <a className="btn btn-primary modal-logs" href={selectedRun.logs_url} target="_blank" rel="noreferrer">Open run on GitHub ↗</a>}</section></div>}
  </div>;
}

export default App;
