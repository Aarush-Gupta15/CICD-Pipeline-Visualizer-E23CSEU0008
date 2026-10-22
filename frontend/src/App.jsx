import { useEffect, useMemo, useState } from 'react';

const stageIcons = { Build: '⌘', Test: '✓', Security: '◇', Docker: '▣', Deploy: '↗' };
const statusLabel = { success: 'Passed', failure: 'Failed', running: 'Running', queued: 'Queued', cancelled: 'Cancelled', skipped: 'Skipped' };
const uiStatus = { success: 'success', failure: 'failed', running: 'running', queued: 'queued', cancelled: 'cancelled', skipped: 'skipped' };
const rangeLabel = { '7': 'Last 7 days', '30': 'Last 30 days', all: 'All time' };
const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '';

const formatDuration = (seconds = 0) => {
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return mins ? `${mins}m ${String(secs).padStart(2, '0')}s` : `${secs}s`;
};

const relativeTime = (value) => {
  if (!value) return '—';
  const seconds = Math.max(0, Math.floor((Date.now() - new Date(value).getTime()) / 1000));
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} hour${Math.floor(seconds / 3600) === 1 ? '' : 's'} ago`;
  return `${Math.floor(seconds / 86400)} day${Math.floor(seconds / 86400) === 1 ? '' : 's'} ago`;
};

const triggerLabel = (trigger) => ({ push: 'Push', pull_request: 'Pull request', manual: 'Manual', schedule: 'Schedule' }[trigger] || trigger);

function Icon({ children, size = 18 }) {
  return <span className="icon" style={{ fontSize: size }} aria-hidden="true">{children}</span>;
}

function App() {
  const [workflows, setWorkflows] = useState([]);
  const [workflowId, setWorkflowId] = useState('');
  const [branch, setBranch] = useState('all');
  const [range, setRange] = useState('7');
  const [filter, setFilter] = useState('All runs');
  const [showAllRuns, setShowAllRuns] = useState(false);
  const [allRuns, setAllRuns] = useState([]);
  const [dashboard, setDashboard] = useState(null);
  const [selectedRunId, setSelectedRunId] = useState(null);
  const [selectedStage, setSelectedStage] = useState('');
  const [showDetails, setShowDetails] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  const [loading, setLoading] = useState(true);
  const [apiError, setApiError] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    async function loadWorkflows() {
      try {
        const response = await fetch(`${API_BASE_URL}/api/workflows/`, { signal: controller.signal });
        if (!response.ok) throw new Error(`API returned ${response.status}`);
        const payload = await response.json();
        setWorkflows(payload);
        setWorkflowId((current) => current || (payload[0] ? String(payload[0].id) : ''));
        if (!payload.length) setLoading(false);
      } catch (error) {
        if (!controller.signal.aborted) {
          setApiError(error.message || 'Could not load workflows.');
          setLoading(false);
        }
      }
    }
    loadWorkflows();
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!workflowId) return undefined;
    const controller = new AbortController();
    const params = new URLSearchParams({ workflow_id: workflowId, days: range, limit: showAllRuns ? '100' : '10' });
    if (branch !== 'all') params.set('branch', branch);
    const runsParams = new URLSearchParams({ workflow_id: workflowId });

    async function loadDashboard() {
      setLoading(true);
      setApiError('');
      try {
        const [dashboardResponse, runsResponse] = await Promise.all([
          fetch(`${API_BASE_URL}/api/dashboard/?${params}`, { signal: controller.signal }),
          fetch(`${API_BASE_URL}/api/runs/?${runsParams}`, { signal: controller.signal }),
        ]);
        if (!dashboardResponse.ok) throw new Error(`Dashboard API returned ${dashboardResponse.status}`);
        if (!runsResponse.ok) throw new Error(`Run history API returned ${runsResponse.status}`);
        const [payload, runList] = await Promise.all([dashboardResponse.json(), runsResponse.json()]);
        setDashboard(payload);
        setAllRuns(runList);
        setSelectedRunId((current) => {
          const stillVisible = payload.recent_runs?.some((run) => String(run.id) === String(current));
          return stillVisible ? current : (payload.latest_run ? String(payload.latest_run.id) : null);
        });
      } catch (error) {
        if (!controller.signal.aborted) setApiError(error.message || 'Could not load dashboard data.');
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }

    loadDashboard();
    return () => controller.abort();
  }, [workflowId, branch, range, showAllRuns, refreshKey]);

  useEffect(() => {
    if (!showDetails) return undefined;
    const closeOnEscape = (event) => { if (event.key === 'Escape') setShowDetails(false); };
    window.addEventListener('keydown', closeOnEscape);
    return () => window.removeEventListener('keydown', closeOnEscape);
  }, [showDetails]);

  const recentRuns = dashboard?.recent_runs || [];
  const shown = recentRuns.filter((run) => filter === 'All runs' || statusLabel[run.status] === filter);
  const metrics = dashboard?.metrics || {};
  const executionTrend = dashboard?.execution_trend || [];
  const maxDuration = Math.max(...executionTrend.map((run) => run.duration_seconds), 1);
  const bars = executionTrend.map((run) => ({ ...run, height: Math.max(10, Math.round((run.duration_seconds / maxDuration) * 100)) }));
  const successRate = Number(metrics.success_rate || 0);
  const averageDuration = formatDuration(metrics.average_duration_seconds || 0);
  const latestRun = dashboard?.latest_run;
  const selectedRun = recentRuns.find((run) => String(run.id) === String(selectedRunId)) || latestRun;
  const stages = selectedRun?.stages || [];
  const failedStage = stages.find((stage) => stage.status === 'failure');
  const failureText = selectedRun?.failure_summary || failedStage?.failure_message || 'No failure details provided.';
  const branches = useMemo(() => [...new Set(allRuns.map((run) => run.branch).filter(Boolean))].sort(), [allRuns]);

  const refreshDashboard = () => setRefreshKey((value) => value + 1);
  const changeWorkflow = (event) => {
    setWorkflowId(event.target.value);
    setBranch('all');
    setSelectedRunId(null);
  };

  return <div className="app-shell" id="overview">
    <aside className="sidebar">
      <div className="brand"><div className="brand-mark"><span></span><span></span><span></span></div><span>pulse<span className="brand-dot">.</span></span></div>
      <div className="workspace"><div className="workspace-avatar">A</div><div><strong>Aarush Gupta</strong><small>Personal workspace</small></div><span className="chevron">⌄</span></div>
      <div className="side-label">WORKSPACE</div>
      <nav>
        <a className="nav-item active" href="#overview"><Icon>▦</Icon>Overview</a>
        <a className="nav-item" href="#workflow-select"><Icon>⌁</Icon>Workflows<span className="nav-count">{workflows.length}</span></a>
        <a className="nav-item" href="#run-history"><Icon>◷</Icon>Run history</a>
        <a className="nav-item" href="#analytics"><Icon>◈</Icon>Analytics</a>
      </nav>
      <div className="side-label repo-label">REPOSITORY</div>
      <div className="repo-mini"><div className="repo-avatar">◉</div><div><strong>{dashboard?.repository?.name || 'Repository'}</strong><small>{dashboard?.repository?.owner || 'GitHub'}</small></div><span className="chevron">⌄</span></div>
      <div className="side-bottom">
        <div className="connection"><span className={`live-dot ${apiError ? 'offline-dot' : ''}`}></span><span>{apiError ? 'Backend disconnected' : loading ? 'Connecting to API…' : 'Django API connected'}</span><Icon>↗</Icon></div>
        <div className="profile"><div className="profile-avatar">AG</div><div><strong>Aarush Gupta</strong><small>Demo workspace</small></div><span className="chevron">···</span></div>
      </div>
    </aside>

    <main className="main-area">
      <header className="topbar"><div className="breadcrumbs"><span>Repositories</span><b>/</b><strong>{dashboard?.repository?.name || 'Repository'}</strong><b>/</b><strong>Overview</strong></div><div className="top-actions"><div className="top-avatar">AG</div></div></header>
      <div className="content">
        {apiError && <div className="api-alert"><strong>Backend unavailable</strong><span>{apiError}. Start Django on port 8000, then refresh.</span><button className="alert-refresh" onClick={refreshDashboard}>Retry</button></div>}
        {!apiError && !loading && workflows.length === 0 && <div className="api-alert"><strong>No workflows found</strong><span>Add an active workflow in the Django API to populate this demo.</span></div>}

        <div className="page-heading"><div><div className="eyebrow"><span className="repo-symbol">◉</span> {dashboard?.repository?.owner?.toUpperCase() || 'REPOSITORY'} <span className="slash">/</span> {dashboard?.repository?.name?.toUpperCase() || '—'} <span className="visibility">{dashboard?.repository?.visibility?.toUpperCase() || 'REPOSITORY'}</span></div><h1>Pipeline overview</h1><p className="subtitle">A clear view of your delivery health and recent activity.</p></div><div className="heading-actions"><a className="btn btn-secondary" href={dashboard?.repository?.html_url || 'https://github.com'} target="_blank" rel="noreferrer"><Icon>⌘</Icon> View on GitHub <span className="external">↗</span></a><button className="btn btn-primary" onClick={refreshDashboard} disabled={loading || !workflowId}><Icon>↻</Icon> {loading ? 'Loading…' : 'Refresh data'}</button></div></div>

        <div className="selectors">
          <label className="selector" id="workflow-select"><span className="selector-label">WORKFLOW</span><span className="selector-value"><span className="workflow-icon">ϟ</span><select aria-label="Select workflow" value={workflowId} onChange={changeWorkflow} disabled={!workflows.length}>{workflows.map((workflow) => <option key={workflow.id} value={workflow.id}>{workflow.name}</option>)}</select></span><span className="chevron">⌄</span></label>
          <span className="selector-divider"></span>
          <label className="selector"><span className="selector-label">BRANCH</span><span className="selector-value"><span className="branch-icon">⑂</span><select aria-label="Filter by branch" value={branch} onChange={(event) => setBranch(event.target.value)}><option value="all">All branches</option>{branches.map((name) => <option key={name} value={name}>{name}</option>)}</select></span><span className="chevron">⌄</span></label>
          <div className="updated">{loading ? 'Loading API…' : apiError ? 'API unavailable' : <><span className="live-dot"></span> Synced just now</>}</div>
        </div>

        <section className="kpi-grid">
          <article className="kpi-card"><div className="kpi-top"><span>Total runs</span><span className="kpi-icon blue">▤</span></div><div className="kpi-value">{metrics.total_runs ?? 0}</div><div className="kpi-foot"><span className="trend-up">{metrics.total_runs ?? 0}</span><span>recorded workflow runs</span><div className="sparkline"><svg viewBox="0 0 80 24"><path d="M1 19 L13 15 L25 17 L37 8 L49 13 L61 5 L79 2" /></svg></div></div></article>
          <article className="kpi-card"><div className="kpi-top"><span>Success rate</span><span className="kpi-icon green">↗</span></div><div className="kpi-value">{successRate}<span className="unit">%</span></div><div className="kpi-foot"><span className="trend-up">{successRate}%</span><span>of completed runs</span><div className="sparkline green-line"><svg viewBox="0 0 80 24"><path d="M1 18 L13 14 L25 17 L37 10 L49 12 L61 5 L79 3" /></svg></div></div></article>
          <article className="kpi-card"><div className="kpi-top"><span>Average duration</span><span className="kpi-icon violet">◷</span></div><div className="kpi-value">{averageDuration}</div><div className="kpi-foot"><span className="trend-good">{averageDuration}</span><span>mean completed run</span><div className="sparkline violet-line"><svg viewBox="0 0 80 24"><path d="M1 3 L13 8 L25 5 L37 12 L49 9 L61 17 L79 20" /></svg></div></div></article>
          <article className="kpi-card"><div className="kpi-top"><span>Failed runs</span><span className="kpi-icon red">!</span></div><div className="kpi-value">{metrics.failed_runs ?? 0}</div><div className="kpi-foot"><span className="trend-down">{metrics.failed_runs ?? 0}</span><span>failed workflow runs</span><div className="sparkline red-line"><svg viewBox="0 0 80 24"><path d="M1 4 L13 10 L25 7 L37 16 L49 13 L61 20 L79 22" /></svg></div></div></article>
        </section>

        <section className="panel pipeline-panel"><div className="section-head"><div><div className="section-kicker">{selectedRun && latestRun && selectedRun.id !== latestRun.id ? 'SELECTED EXECUTION' : 'LATEST EXECUTION'}</div><h2>Pipeline run <span className="muted-id">{selectedRun ? `#${selectedRun.run_number}` : '—'}</span>{selectedRun && <span className={`status-pill ${selectedRun.status === 'failure' ? 'failed-pill' : 'status-neutral'}`}><i></i> {statusLabel[selectedRun.status] || selectedRun.status}</span>}</h2></div><button className="text-link" onClick={() => setShowDetails(true)} disabled={!selectedRun}>Full run details <span>↗</span></button></div>
          <div className="run-meta"><span><Icon>⑂</Icon> {selectedRun?.branch || '—'}</span><span><Icon>⌘</Icon> <code>{selectedRun?.commit_sha?.slice(0, 7) || '—'}</code> {selectedRun?.commit_message || 'No commit message'}</span><span><Icon>♧</Icon> {selectedRun?.actor || 'Unknown actor'}</span><span><Icon>◷</Icon> {selectedRun?.created_at ? new Date(selectedRun.created_at).toLocaleString() : '—'}</span><span className="meta-duration"><Icon>◷</Icon> {formatDuration(selectedRun?.duration_seconds || 0)}</span></div>
          <div className="pipeline-flow">{stages.map((stage, index) => <div className={`stage-wrap ${index === stages.length - 1 ? 'last' : ''}`} key={stage.id}><button className={`stage-node ${uiStatus[stage.status] || 'queued'} ${selectedStage === stage.name ? 'chosen' : ''}`} onClick={() => setSelectedStage(stage.name)} aria-pressed={selectedStage === stage.name}><div className="stage-node-top"><span className="stage-glyph">{stageIcons[stage.name] || '◈'}</span><span className="stage-check">{stage.status === 'failure' ? '×' : stage.status === 'running' ? '↻' : stage.status === 'queued' ? '·' : stage.status === 'skipped' ? '–' : '✓'}</span></div><strong>{stage.name}</strong><small>{stage.detail}</small><div className="stage-time">◷ <span>{formatDuration(stage.duration_seconds)}</span></div></button>{index < stages.length - 1 && <div className={`flow-line ${stage.status === 'success' ? 'done' : ''}`}><span></span></div>}</div>)}</div>
          <div className={`failure-callout ${selectedRun?.status === 'failure' ? '' : 'success-callout'}`}><div className="failure-icon">{selectedRun?.status === 'failure' ? '!' : '✓'}</div><div className="failure-copy"><strong>{selectedRun?.status === 'failure' ? `${failedStage?.name || 'Pipeline'} failed` : selectedRun ? 'No pipeline failure' : 'No run data yet'}</strong><span>{selectedRun?.status === 'failure' ? failureText : 'Failure details will appear here when a run fails.'}</span></div><div className="failure-error"><span>{selectedRun?.status === 'failure' ? 'FAILURE DETAIL' : 'LATEST STATUS'}</span><code>{selectedRun?.status ? statusLabel[selectedRun.status] || selectedRun.status : 'Waiting for data'}</code></div>{selectedRun?.logs_url && <a className="btn btn-log" href={selectedRun.logs_url} target="_blank" rel="noreferrer">View logs <span>↗</span></a>}</div>
        </section>

        <div className="lower-grid">
          <section className="panel history-panel" id="run-history"><div className="section-head compact"><div><div className="section-kicker">ACTIVITY</div><h2>{showAllRuns ? 'Run history' : 'Recent runs'}</h2></div><button className="text-link" onClick={() => setShowAllRuns((value) => !value)}>{showAllRuns ? 'Show recent' : 'View all'} <span>{showAllRuns ? '↩' : '→'}</span></button></div>
            <div className="filter-row">{['All runs', 'Passed', 'Failed'].map((value) => <button key={value} className={`filter-chip ${filter === value ? 'selected' : ''}`} onClick={() => setFilter(value)}>{value}{value === 'All runs' && <span> {recentRuns.length}</span>}</button>)}<label className="more-filter"><span className="sr-only">Filter run history by date</span><select value={range} onChange={(event) => setRange(event.target.value)}>{Object.entries(rangeLabel).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select><span aria-hidden="true">⌄</span></label></div>
            <div className="table-wrap"><table><thead><tr><th>RUN</th><th>COMMIT</th><th>STATUS</th><th>DURATION</th><th>TRIGGER</th><th>WHEN</th></tr></thead><tbody>{shown.map((run) => <tr key={run.id} className={String(selectedRunId) === String(run.id) ? 'row-selected' : ''} onClick={() => setSelectedRunId(String(run.id))} onKeyDown={(event) => { if (event.key === 'Enter') setSelectedRunId(String(run.id)); }} tabIndex="0"><td><strong>#{run.run_number}</strong><small>{run.commit_message}</small></td><td><code>{run.commit_sha?.slice(0, 7) || '—'}</code><small className="branch-cell">⑂ {run.branch}</small></td><td><span className={`table-status ${run.status === 'failure' ? 'table-failed' : run.status === 'success' ? 'table-passed' : 'table-running'}`}><i></i>{statusLabel[run.status] || run.status}</span></td><td>{formatDuration(run.duration_seconds)}</td><td>{triggerLabel(run.trigger)}</td><td className="when-cell">{relativeTime(run.created_at)}</td></tr>)}</tbody></table>{shown.length === 0 && <div className="empty-state">No {filter.toLowerCase()} in this time range.</div>}</div>
          </section>
          <section className="panel trend-panel" id="analytics"><div className="section-head compact"><div><div className="section-kicker">PERFORMANCE</div><h2>Execution time</h2></div><span className="range-display">{rangeLabel[range]}</span></div><div className="chart-legend"><span><i className="legend-dot"></i> Duration</span><span><i className="legend-dash"></i> Average <b>{averageDuration}</b></span></div><div className="chart"><div className="y-labels"><span>6m</span><span>4m</span><span>2m</span><span>0</span></div><div className="plot"><div className="grid-line l1"></div><div className="grid-line l2"></div><div className="grid-line l3"></div><div className="avg-line"><span>{averageDuration}</span></div><div className="bars">{bars.map((run, index) => <div className={`bar ${index === bars.length - 1 ? 'bar-current' : ''}`} key={run.run_number} style={{ height: `${run.height}%` }}><span className="bar-tooltip">{formatDuration(run.duration_seconds)}</span></div>)}</div><div className="x-labels"><span>{bars.length ? `#${bars[0].run_number}` : '—'}</span><span>{bars.length > 1 ? `#${bars[Math.floor((bars.length - 1) / 3)].run_number}` : ''}</span><span>{bars.length > 2 ? `#${bars[Math.floor(2 * (bars.length - 1) / 3)].run_number}` : ''}</span><span>{bars.length ? `#${bars[bars.length - 1].run_number}` : '—'}</span></div></div></div><div className="chart-foot"><span><i className="tiny-dot"></i> {bars.length} workflow runs</span><span className="chart-improve">{loading ? 'Loading' : 'API data'}</span></div></section>
        </div>
        <footer><span>Pulse <b>·</b> CI/CD Pipeline Visualizer</span><span>Django REST API <i className={`live-dot ${apiError ? 'offline-dot' : ''}`}></i></span></footer>
      </div>
    </main>

    {showDetails && selectedRun && <div className="modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) setShowDetails(false); }}><section className="run-modal" role="dialog" aria-modal="true" aria-labelledby="run-modal-title"><div className="modal-heading"><div><div className="section-kicker">RUN DETAILS</div><h2 id="run-modal-title">#{selectedRun.run_number} · {selectedRun.commit_message || 'Pipeline run'}</h2></div><button className="modal-close" onClick={() => setShowDetails(false)} aria-label="Close run details">×</button></div><div className="modal-meta"><span><b>Status</b><span className={`table-status ${selectedRun.status === 'failure' ? 'table-failed' : 'table-passed'}`}>{statusLabel[selectedRun.status] || selectedRun.status}</span></span><span><b>Branch</b>{selectedRun.branch}</span><span><b>Commit</b><code>{selectedRun.commit_sha || '—'}</code></span><span><b>Triggered by</b>{selectedRun.actor || 'Unknown'}</span><span><b>Started</b>{selectedRun.created_at ? new Date(selectedRun.created_at).toLocaleString() : '—'}</span><span><b>Duration</b>{formatDuration(selectedRun.duration_seconds)}</span></div><h3 className="modal-subhead">Pipeline stages</h3><div className="modal-stage-list">{stages.map((stage) => <div className="modal-stage" key={stage.id}><span className={`modal-stage-status ${uiStatus[stage.status] || 'queued'}`}>{stage.status === 'failure' ? '×' : '✓'}</span><div><strong>{stage.name}</strong><small>{stage.detail}{stage.failure_message ? ` · ${stage.failure_message}` : ''}</small></div><code>{formatDuration(stage.duration_seconds)}</code></div>)}</div>{selectedRun.failure_summary && <div className="modal-failure"><strong>Failure summary</strong><span>{selectedRun.failure_summary}</span></div>}{selectedRun.logs_url && <a className="btn btn-primary modal-logs" href={selectedRun.logs_url} target="_blank" rel="noreferrer">Open run logs ↗</a>}</section></div>}
  </div>;
}

export default App;
