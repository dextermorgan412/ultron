import { useCallback, useEffect, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { useSearchParams } from 'react-router';
import {
  addMemory,
  addMcpServer,
  addReminder,
  addVaultDocument,
  createTask,
  deepResearch,
  deleteMemory,
  deleteReminder,
  getAuditLog,
  getHybridStatus,
  getInvestigationReport,
  getModes,
  getOverview,
  getProviders,
  indexVaultPath,
  investigateOsint,
  listDevices,
  listInvestigations,
  listMemories,
  listMcpServers,
  listPlugins,
  listReminders,
  listTasks,
  listVaultDocuments,
  morningBrief,
  planRouting,
  registerDevice,
  revokeDevice,
  searchMemories,
  searchVault,
  setPluginEnabled,
  summarizeVaultDocument,
} from '../lib/centres-api';
import type {
  CentresOverview,
  DeepResearchResult,
  OsintInvestigation,
  RegisterDeviceResponse,
  RoutingPlan,
  VaultSearchResult,
} from '../lib/centres-api';

// ---------------------------------------------------------------------------
// Shared styling (page-level dark theme, independent of the app theme)
// ---------------------------------------------------------------------------

const panelClass = 'rounded-xl border border-white/10 bg-slate-950 p-4';
const inputClass =
  'w-full rounded-lg border border-white/10 bg-black/40 px-3 py-2 text-sm text-slate-200 placeholder:text-slate-500 focus:border-cyan-400/60 focus:outline-none disabled:opacity-50';
const labelClass = 'block text-xs font-medium uppercase tracking-wide text-slate-400';
const primaryButtonClass =
  'rounded-lg bg-cyan-400 px-4 py-2 text-sm font-medium text-slate-950 hover:bg-cyan-300 disabled:cursor-not-allowed disabled:opacity-50 cursor-pointer';
const secondaryButtonClass =
  'rounded-lg border border-white/10 bg-white/5 px-3 py-1.5 text-sm text-slate-200 hover:bg-white/10 disabled:cursor-not-allowed disabled:opacity-50 cursor-pointer';
const badgeClass =
  'inline-flex rounded-full border border-white/10 bg-white/5 px-2 py-0.5 text-xs text-slate-300';
const preClass =
  'overflow-x-auto whitespace-pre-wrap break-words rounded-lg border border-white/10 bg-black/40 p-3 text-xs leading-5 text-slate-300';

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return null;
}

function displayValue(value: unknown): string {
  if (value === null || value === undefined) return 'Unknown';
  if (typeof value === 'string') return value === '' ? 'Unknown' : value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return JSON.stringify(value);
}

function reachableLabel(value: boolean | null | undefined): string {
  if (value === true) return 'Reachable';
  if (value === false) return 'Unreachable';
  return 'Unknown';
}

function healthyLabel(value: boolean | null | undefined): string {
  if (value === true) return 'Healthy';
  if (value === false) return 'Unhealthy';
  return 'Unknown';
}

function messageFromResult(value: unknown): string {
  if (typeof value === 'string') return value;
  const record = asRecord(value);
  if (record) {
    for (const key of ['message', 'detail', 'error', 'result']) {
      const field = record[key];
      if (typeof field === 'string' && field !== '') return field;
    }
  }
  return JSON.stringify(value) ?? String(value);
}

// ---------------------------------------------------------------------------
// Generic load hook: loading / error / data + manual reload.
// The loader closure is captured on each reload-triggered effect run, so
// filter changes applied together with reload() fetch with fresh values.
// ---------------------------------------------------------------------------

function useLoad<T>(load: () => Promise<T>): {
  data: T | null;
  error: string | null;
  loading: boolean;
  reload: () => void;
} {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [nonce, setNonce] = useState<number>(0);

  const reload = useCallback((): void => {
    setNonce((n) => n + 1);
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    load()
      .then((value) => {
        if (!cancelled) setData(value);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(errorText(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nonce]);

  return { data, error, loading, reload };
}

// ---------------------------------------------------------------------------
// Shared presentational pieces
// ---------------------------------------------------------------------------

function LoadingPanel({ label }: { label: string }) {
  return (
    <div className={panelClass} role="status">
      <p className="text-sm text-slate-400">Loading {label}…</p>
    </div>
  );
}

function UnavailablePanel({
  error,
  onRetry,
}: {
  error: string;
  onRetry?: () => void;
}) {
  return (
    <div className={`${panelClass} border-red-400/30`} role="alert">
      <h3 className="text-sm font-semibold text-red-300">Unavailable</h3>
      <p className="mt-2 break-words text-sm text-slate-300">{error}</p>
      {onRetry && (
        <button type="button" onClick={onRetry} className={`${secondaryButtonClass} mt-3`}>
          Retry
        </button>
      )}
    </div>
  );
}

function ErrorNotice({ error }: { error: string }) {
  return (
    <div
      className="rounded-xl border border-red-400/30 bg-red-950/40 p-3 text-sm text-red-200"
      role="alert"
    >
      <span className="font-semibold">Error: </span>
      <span className="break-words">{error}</span>
    </div>
  );
}

function EmptyPanel({ text }: { text: string }) {
  return (
    <div className={panelClass}>
      <p className="text-sm text-slate-400">{text}</p>
    </div>
  );
}

function JsonPanel({ title, value }: { title: string; value: unknown }) {
  return (
    <section className={panelClass}>
      <h3 className="mb-3 text-sm font-semibold text-slate-100">{title}</h3>
      <pre className={preClass}>{JSON.stringify(value, null, 2) ?? String(value)}</pre>
    </section>
  );
}

function StatCard({
  label,
  value,
  detail,
}: {
  label: string;
  value: string;
  detail?: string;
}) {
  return (
    <div className={panelClass}>
      <p className={labelClass}>{label}</p>
      <p className="mt-2 text-xl font-semibold text-cyan-300">{value}</p>
      {detail && <p className="mt-1 text-xs text-slate-400">{detail}</p>}
    </div>
  );
}

function SectionHeading({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
      <h2 className="text-lg font-semibold text-slate-100">{title}</h2>
      {children}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Mission Control
// ---------------------------------------------------------------------------

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: string; platform: string }>;
}

export function MissionControlOverview({ overview }: { overview: CentresOverview }) {
  const [installPrompt, setInstallPrompt] = useState<BeforeInstallPromptEvent | null>(null);

  useEffect(() => {
    const handler = (event: Event): void => {
      event.preventDefault();
      setInstallPrompt(event as BeforeInstallPromptEvent);
    };
    window.addEventListener('beforeinstallprompt', handler);
    return () => window.removeEventListener('beforeinstallprompt', handler);
  }, []);

  const hybridRecord = asRecord(overview.hybrid);
  const localOnlyValue =
    hybridRecord && typeof hybridRecord.local_only === 'boolean'
      ? hybridRecord.local_only
      : null;
  const configuredCount = overview.providers.filter((p) => p.configured).length;

  const handleInstall = async (): Promise<void> => {
    if (!installPrompt) return;
    try {
      await installPrompt.prompt();
      await installPrompt.userChoice;
    } catch {
      // The browser prompt was dismissed or unavailable; nothing else to do.
    }
    setInstallPrompt(null);
  };

  return (
    <div className="space-y-4">
      <section className={panelClass}>
        <h3 className="text-sm font-semibold text-slate-100">Install ULTRON</h3>
        {installPrompt ? (
          <div className="mt-3">
            <button
              type="button"
              onClick={() => void handleInstall()}
              className={primaryButtonClass}
            >
              Install app
            </button>
          </div>
        ) : (
          <p className="mt-2 text-sm text-slate-400">
            On Android: browser menu → Install app
          </p>
        )}
      </section>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
        <StatCard
          label="Health"
          value={overview.health?.status ? overview.health.status : 'Unknown'}
        />
        <StatCard label="Approvals pending" value={String(overview.approvals_pending)} />
        <StatCard
          label="Active providers"
          value={`${configuredCount} configured`}
          detail={`${overview.providers.length} provider(s) returned by the server`}
        />
        <StatCard
          label="Reminders"
          value={String(overview.automation?.reminders ?? 'Unknown')}
        />
        <StatCard label="Tasks" value={String(overview.automation?.tasks ?? 'Unknown')} />
        <StatCard
          label="Hybrid local_only"
          value={localOnlyValue === null ? 'Unknown' : String(localOnlyValue)}
          detail="As reported in the overview hybrid payload"
        />
      </div>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
        <JsonPanel title="Server info" value={overview.info} />
        <JsonPanel title="Hybrid" value={overview.hybrid} />
        <JsonPanel title="Devices" value={overview.devices} />
      </div>
    </div>
  );
}

function MissionControlTab() {
  const { data, error, loading, reload } = useLoad(getOverview);

  if (loading && !data) return <LoadingPanel label="mission control overview" />;
  if (error && !data) return <UnavailablePanel error={error} onRetry={reload} />;
  if (!data) return <EmptyPanel text="No overview returned by the server." />;

  return (
    <div className="space-y-4">
      {error && <ErrorNotice error={error} />}
      <MissionControlOverview overview={data} />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Intelligence
// ---------------------------------------------------------------------------

function IntelligenceTab() {
  const modesLoad = useLoad(getModes);
  const modes = modesLoad.data?.modes ?? [];

  const [text, setText] = useState('');
  const [mode, setMode] = useState('');
  const [taskKind, setTaskKind] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<RoutingPlan | null>(null);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    if (!text.trim()) {
      setError('Enter text to plan routing.');
      return;
    }
    setPending(true);
    setError(null);
    try {
      const plan = await planRouting({
        text: text.trim(),
        ...(mode ? { mode } : {}),
        ...(taskKind.trim() ? { task_kind: taskKind.trim() } : {}),
      });
      setResult(plan);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setPending(false);
    }
  };

  return (
    <div className="space-y-4">
      <section className={panelClass}>
        <SectionHeading title="Routing planner" />
        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-3">
          <label className="block">
            <span className={labelClass}>Text</span>
            <textarea
              className={`${inputClass} mt-1`}
              value={text}
              onChange={(e) => setText(e.target.value)}
              rows={3}
              placeholder="Text to route"
            />
          </label>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <label className="block">
              <span className={labelClass}>Mode (optional)</span>
              <select
                className={`${inputClass} mt-1`}
                value={mode}
                onChange={(e) => setMode(e.target.value)}
              >
                <option value="">Server default</option>
                {modes.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.label} ({m.id})
                  </option>
                ))}
              </select>
            </label>
            <label className="block">
              <span className={labelClass}>Task kind (optional)</span>
              <input
                className={`${inputClass} mt-1`}
                value={taskKind}
                onChange={(e) => setTaskKind(e.target.value)}
                placeholder="e.g. chat, coding"
              />
            </label>
          </div>
          <button type="submit" disabled={pending} className={primaryButtonClass}>
            {pending ? 'Planning…' : 'Plan routing'}
          </button>
        </form>
        {error && (
          <div className="mt-3">
            <ErrorNotice error={error} />
          </div>
        )}
        {result && (
          <div className="mt-4 space-y-3">
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
              <StatCard label="Mode" value={result.mode || 'Unknown'} />
              <StatCard label="Tier" value={result.tier || 'Unknown'} />
              <StatCard label="Complexity score" value={String(result.complexity_score)} />
              <StatCard label="Private" value={String(result.private)} />
            </div>
            <div>
              <h4 className="mb-2 text-sm font-semibold text-slate-100">Distribution</h4>
              <pre className={preClass}>
                {JSON.stringify(result.distribution, null, 2) ?? String(result.distribution)}
              </pre>
            </div>
            <div>
              <h4 className="mb-2 text-sm font-semibold text-slate-100">Candidates</h4>
              {result.candidates.length === 0 ? (
                <p className="text-sm text-slate-400">No candidates returned.</p>
              ) : (
                <ul className="space-y-2">
                  {result.candidates.map((candidate, index) => (
                    <li
                      key={`${candidate.engine}-${candidate.model}-${index}`}
                      className="rounded-lg border border-white/10 bg-black/40 p-3 text-sm text-slate-300"
                    >
                      <span className="font-medium text-slate-100">{candidate.engine}</span>{' '}
                      · {candidate.model} · {candidate.provider} ·{' '}
                      {candidate.local ? 'Local' : 'Cloud'}
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <div>
              <h4 className="mb-2 text-sm font-semibold text-slate-100">Rationale</h4>
              {result.rationale.length === 0 ? (
                <p className="text-sm text-slate-400">No rationale returned.</p>
              ) : (
                <ul className="list-disc space-y-1 pl-5 text-sm text-slate-300">
                  {result.rationale.map((line, index) => (
                    <li key={index}>{line}</li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        )}
      </section>

      <section>
        <SectionHeading title="Modes" />
        {modesLoad.loading && !modesLoad.data ? (
          <LoadingPanel label="hybrid modes" />
        ) : modesLoad.error && !modesLoad.data ? (
          <UnavailablePanel error={modesLoad.error} onRetry={modesLoad.reload} />
        ) : modes.length === 0 ? (
          <EmptyPanel text="No modes returned by the server." />
        ) : (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
            {modes.map((modeItem) => (
              <div key={modeItem.id} className={panelClass}>
                <h3 className="text-sm font-semibold text-slate-100">{modeItem.label}</h3>
                <p className="mt-1 text-xs text-slate-500">{modeItem.id}</p>
                <p className="mt-2 text-sm text-slate-300">{modeItem.description}</p>
                <div className="mt-3 flex flex-wrap gap-2">
                  <span className={badgeClass}>Tier: {modeItem.tier}</span>
                  {modeItem.local_only && <span className={badgeClass}>Local only</span>}
                  {modeItem.cloud_only && <span className={badgeClass}>Cloud only</span>}
                  {modeItem.agent && <span className={badgeClass}>Agent</span>}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Providers
// ---------------------------------------------------------------------------

function ReachableRow({
  label,
  value,
}: {
  label: string;
  value: boolean | null | undefined;
}) {
  return (
    <div className="flex items-center justify-between rounded-lg border border-white/10 bg-black/40 px-3 py-2">
      <span className="text-sm text-slate-300">{label}</span>
      <span className={badgeClass}>{reachableLabel(value)}</span>
    </div>
  );
}

function ProvidersTab() {
  const providersLoad = useLoad(getProviders);
  const statusLoad = useLoad(getHybridStatus);

  return (
    <div className="space-y-4">
      <section>
        <SectionHeading title="Providers">
          {providersLoad.data && (
            <span className={badgeClass}>
              Local only: {String(providersLoad.data.local_only)}
            </span>
          )}
        </SectionHeading>
        {providersLoad.loading && !providersLoad.data ? (
          <LoadingPanel label="providers" />
        ) : providersLoad.error && !providersLoad.data ? (
          <UnavailablePanel error={providersLoad.error} onRetry={providersLoad.reload} />
        ) : !providersLoad.data || providersLoad.data.providers.length === 0 ? (
          <EmptyPanel text="No providers returned by the server." />
        ) : (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
            {providersLoad.data.providers.map((provider) => (
              <div key={provider.id} className={panelClass}>
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <h3 className="text-sm font-semibold text-slate-100">{provider.label}</h3>
                    <p className="mt-1 text-xs text-slate-500">{provider.id}</p>
                  </div>
                  <span className={badgeClass}>
                    {provider.configured ? 'Configured' : 'Not configured'}
                  </span>
                </div>
                <div className="mt-3 flex flex-wrap gap-2">
                  {provider.local && <span className={badgeClass}>Local</span>}
                  <span className={badgeClass}>
                    Env key: {provider.env_key ?? 'None'}
                  </span>
                </div>
                <p className="mt-3 text-sm text-slate-300">
                  Models: {provider.models.length > 0 ? provider.models.join(', ') : 'None listed'}
                </p>
                <p className="mt-2 text-xs leading-5 text-slate-400">
                  Calls: {provider.stats.calls} · Successes: {provider.stats.successes} ·
                  Failures: {provider.stats.failures} · Avg latency:{' '}
                  {typeof provider.stats.avg_latency_ms === 'number'
                    ? `${provider.stats.avg_latency_ms} ms`
                    : 'Unknown'}
                </p>
              </div>
            ))}
          </div>
        )}
      </section>

      <section>
        <SectionHeading title="Hybrid status" />
        {statusLoad.loading && !statusLoad.data ? (
          <LoadingPanel label="hybrid status" />
        ) : statusLoad.error && !statusLoad.data ? (
          <UnavailablePanel error={statusLoad.error} onRetry={statusLoad.reload} />
        ) : !statusLoad.data ? (
          <EmptyPanel text="No hybrid status returned by the server." />
        ) : (
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
              <ReachableRow label="OmniRoute" value={statusLoad.data.omniroute?.reachable ?? null} />
              <ReachableRow label="Ollama" value={statusLoad.data.ollama?.reachable ?? null} />
              <div className="flex items-center justify-between rounded-lg border border-white/10 bg-black/40 px-3 py-2">
                <span className="text-sm text-slate-300">Local only</span>
                <span className={badgeClass}>{String(statusLoad.data.local_only)}</span>
              </div>
            </div>
            {statusLoad.data.ollama?.models && statusLoad.data.ollama.models.length > 0 && (
              <p className="text-sm text-slate-300">
                Ollama models: {statusLoad.data.ollama.models.join(', ')}
              </p>
            )}
            <JsonPanel title="Hybrid status (raw)" value={statusLoad.data} />
          </div>
        )}
      </section>
    </div>
  );
}

// ---------------------------------------------------------------------------
// OSINT Centre
// ---------------------------------------------------------------------------

function OsintTab() {
  const investigationsLoad = useLoad(() => listInvestigations(20));

  const [target, setTarget] = useState('');
  const [kind, setKind] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<OsintInvestigation | null>(null);

  const [reportPendingId, setReportPendingId] = useState<string | null>(null);
  const [reportError, setReportError] = useState<string | null>(null);
  const [reportId, setReportId] = useState<string | null>(null);
  const [reportMarkdown, setReportMarkdown] = useState<string | null>(null);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    if (!target.trim() || !kind.trim()) {
      setError('Enter both a target and a kind.');
      return;
    }
    setPending(true);
    setError(null);
    try {
      const investigation = await investigateOsint({
        target: target.trim(),
        kind: kind.trim(),
      });
      setResult(investigation);
      investigationsLoad.reload();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setPending(false);
    }
  };

  const handleDownloadReport = async (id: string): Promise<void> => {
    setReportPendingId(id);
    setReportError(null);
    try {
      const report = await getInvestigationReport(id);
      setReportId(id);
      setReportMarkdown(report.markdown);
      const blob = new Blob([report.markdown], { type: 'text/markdown;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = `investigation-${id}.md`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setReportError(errorText(err));
    } finally {
      setReportPendingId(null);
    }
  };

  const resultRecord = result ? asRecord(result) : null;
  const sourcesRaw = resultRecord?.sources;
  const sources: unknown[] = Array.isArray(sourcesRaw) ? sourcesRaw : [];
  const investigations = investigationsLoad.data?.investigations ?? [];

  return (
    <div className="space-y-4">
      <section className={panelClass}>
        <SectionHeading title="New investigation" />
        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-3">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <label className="block">
              <span className={labelClass}>Target</span>
              <input
                className={`${inputClass} mt-1`}
                value={target}
                onChange={(e) => setTarget(e.target.value)}
                placeholder="Target to investigate"
              />
            </label>
            <label className="block">
              <span className={labelClass}>Kind</span>
              <input
                className={`${inputClass} mt-1`}
                value={kind}
                onChange={(e) => setKind(e.target.value)}
                placeholder="Investigation kind"
              />
            </label>
          </div>
          <button type="submit" disabled={pending} className={primaryButtonClass}>
            {pending ? 'Investigating…' : 'Investigate'}
          </button>
        </form>
        {error && (
          <div className="mt-3">
            <ErrorNotice error={error} />
          </div>
        )}
      </section>

      {result && (
        <div className="space-y-4">
          {sources.length > 0 && (
            <section className={panelClass}>
              <h3 className="mb-3 text-sm font-semibold text-slate-100">Sources</h3>
              <ul className="space-y-2 text-sm text-slate-300">
                {sources.map((source, index) => {
                  const sourceRecord = asRecord(source);
                  const url =
                    sourceRecord && typeof sourceRecord.url === 'string'
                      ? sourceRecord.url
                      : null;
                  const title = sourceRecord
                    ? displayValue(sourceRecord.title ?? sourceRecord.ref ?? source)
                    : displayValue(source);
                  return (
                    <li key={index} className="break-words">
                      {url ? (
                        <a
                          href={url}
                          target="_blank"
                          rel="noreferrer"
                          className="text-cyan-300 underline hover:text-cyan-200"
                        >
                          {title}
                        </a>
                      ) : (
                        title
                      )}
                      {url && <span className="text-slate-500"> — {url}</span>}
                    </li>
                  );
                })}
              </ul>
            </section>
          )}
          <JsonPanel title="Investigation result" value={result} />
        </div>
      )}

      <section>
        <SectionHeading title="Past investigations" />
        {investigationsLoad.loading && !investigationsLoad.data ? (
          <LoadingPanel label="past investigations" />
        ) : investigationsLoad.error && !investigationsLoad.data ? (
          <UnavailablePanel error={investigationsLoad.error} onRetry={investigationsLoad.reload} />
        ) : investigations.length === 0 ? (
          <EmptyPanel text="No past investigations returned by the server." />
        ) : (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
            {investigations.map((investigation) => (
              <div key={investigation.id} className={panelClass}>
                <h3 className="break-words text-sm font-semibold text-slate-100">
                  {investigation.target}
                </h3>
                <p className="mt-1 text-xs text-slate-500">{investigation.id}</p>
                <p className="mt-2 text-sm text-slate-300">
                  Kind: {investigation.kind} · Confidence:{' '}
                  {displayValue(investigation.overall_confidence)}
                </p>
                <p className="mt-1 text-xs text-slate-400">{investigation.created_at}</p>
                <button
                  type="button"
                  disabled={reportPendingId === investigation.id}
                  onClick={() => void handleDownloadReport(investigation.id)}
                  className={`${secondaryButtonClass} mt-3`}
                >
                  {reportPendingId === investigation.id ? 'Loading report…' : 'Download report'}
                </button>
              </div>
            ))}
          </div>
        )}
        {reportError && (
          <div className="mt-3">
            <ErrorNotice error={reportError} />
          </div>
        )}
        {reportMarkdown !== null && (
          <div className={`${panelClass} mt-4`}>
            <h3 className="mb-3 text-sm font-semibold text-slate-100">
              Report{reportId ? ` — ${reportId}` : ''}
            </h3>
            <pre className={preClass}>{reportMarkdown}</pre>
          </div>
        )}
      </section>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Research Centre
// ---------------------------------------------------------------------------

function ResearchTab() {
  const [query, setQuery] = useState('');
  const [maxSources, setMaxSources] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<DeepResearchResult | null>(null);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    if (!query.trim()) {
      setError('Enter a research query.');
      return;
    }
    let parsedMaxSources: number | undefined;
    if (maxSources.trim() !== '') {
      const parsed = Number.parseInt(maxSources.trim(), 10);
      if (!Number.isInteger(parsed) || parsed < 1) {
        setError('Max sources must be a positive whole number.');
        return;
      }
      parsedMaxSources = parsed;
    }
    setPending(true);
    setError(null);
    try {
      const research = await deepResearch({
        query: query.trim(),
        ...(parsedMaxSources !== undefined ? { max_sources: parsedMaxSources } : {}),
      });
      setResult(research);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setPending(false);
    }
  };

  return (
    <div className="space-y-4">
      <section className={panelClass}>
        <SectionHeading title="Deep research" />
        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-3">
          <label className="block">
            <span className={labelClass}>Query</span>
            <input
              className={`${inputClass} mt-1`}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Research query"
            />
          </label>
          <label className="block max-w-xs">
            <span className={labelClass}>Max sources (optional)</span>
            <input
              className={`${inputClass} mt-1`}
              type="number"
              min={1}
              value={maxSources}
              onChange={(e) => setMaxSources(e.target.value)}
            />
          </label>
          <button type="submit" disabled={pending} className={primaryButtonClass}>
            {pending ? 'Researching…' : 'Run deep research'}
          </button>
        </form>
        {error && (
          <div className="mt-3">
            <ErrorNotice error={error} />
          </div>
        )}
      </section>

      {!result ? (
        <EmptyPanel text="No research run yet. Submit a query above to see the report here." />
      ) : (
        <div className="space-y-4">
          <section className={panelClass}>
            <h3 className="mb-3 text-sm font-semibold text-slate-100">
              Report — {result.query}
            </h3>
            <pre className={preClass}>{result.report_markdown}</pre>
          </section>

          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
            <section className={panelClass}>
              <h3 className="mb-3 text-sm font-semibold text-slate-100">Sources</h3>
              {result.sources.length === 0 ? (
                <p className="text-sm text-slate-400">No sources returned.</p>
              ) : (
                <ul className="space-y-2 text-sm">
                  {result.sources.map((source, index) => (
                    <li key={`${source.ref}-${index}`} className="break-words">
                      <span className="text-slate-500">[{source.ref}] </span>
                      <a
                        href={source.url}
                        target="_blank"
                        rel="noreferrer"
                        className="text-cyan-300 underline hover:text-cyan-200"
                      >
                        {source.title}
                      </a>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            <section className={panelClass}>
              <h3 className="mb-3 text-sm font-semibold text-slate-100">Claims</h3>
              {result.claims.length === 0 ? (
                <p className="text-sm text-slate-400">No claims returned.</p>
              ) : (
                <ul className="list-disc space-y-1 pl-5 text-sm text-slate-300">
                  {result.claims.map((claim, index) => (
                    <li key={index} className="break-words">
                      {displayValue(claim)}
                    </li>
                  ))}
                </ul>
              )}
            </section>

            <section className={panelClass}>
              <h3 className="mb-3 text-sm font-semibold text-slate-100">Contradictions</h3>
              {result.contradictions.length === 0 ? (
                <p className="text-sm text-slate-400">No contradictions returned.</p>
              ) : (
                <ul className="list-disc space-y-1 pl-5 text-sm text-slate-300">
                  {result.contradictions.map((contradiction, index) => (
                    <li key={index} className="break-words">
                      {displayValue(contradiction)}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Plugin & MCP Centre
// ---------------------------------------------------------------------------

function PluginMcpTab() {
  const pluginsLoad = useLoad(listPlugins);
  const serversLoad = useLoad(listMcpServers);

  const [togglingId, setTogglingId] = useState<string | null>(null);
  const [pluginError, setPluginError] = useState<string | null>(null);

  const [serverName, setServerName] = useState('');
  const [serverCommand, setServerCommand] = useState('');
  const [serverArgs, setServerArgs] = useState('');
  const [serverUrl, setServerUrl] = useState('');
  const [serverConfirm, setServerConfirm] = useState(false);
  const [serverPending, setServerPending] = useState(false);
  const [serverError, setServerError] = useState<string | null>(null);
  const [serverMessage, setServerMessage] = useState<string | null>(null);

  const handleTogglePlugin = async (id: string, enabled: boolean): Promise<void> => {
    setTogglingId(id);
    setPluginError(null);
    try {
      await setPluginEnabled(id, !enabled);
      pluginsLoad.reload();
    } catch (err) {
      setPluginError(errorText(err));
    } finally {
      setTogglingId(null);
    }
  };

  const handleAddServer = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    if (!serverName.trim()) {
      setServerError('Enter a server name.');
      return;
    }
    if (!serverConfirm) {
      setServerError('Confirm the new MCP server before adding it.');
      return;
    }
    setServerPending(true);
    setServerError(null);
    setServerMessage(null);
    try {
      const response = await addMcpServer({
        name: serverName.trim(),
        command: serverCommand.trim(),
        args: serverArgs
          .split(',')
          .map((arg) => arg.trim())
          .filter((arg) => arg !== ''),
        url: serverUrl.trim(),
        confirm: true,
      });
      setServerMessage(messageFromResult(response));
      serversLoad.reload();
    } catch (err) {
      setServerError(errorText(err));
    } finally {
      setServerPending(false);
    }
  };

  const plugins = pluginsLoad.data?.plugins ?? [];
  const servers = serversLoad.data?.servers ?? [];

  return (
    <div className="space-y-4">
      <section>
        <SectionHeading title="Plugins" />
        {pluginError && (
          <div className="mb-3">
            <ErrorNotice error={pluginError} />
          </div>
        )}
        {pluginsLoad.loading && !pluginsLoad.data ? (
          <LoadingPanel label="plugins" />
        ) : pluginsLoad.error && !pluginsLoad.data ? (
          <UnavailablePanel error={pluginsLoad.error} onRetry={pluginsLoad.reload} />
        ) : plugins.length === 0 ? (
          <EmptyPanel text="No plugins returned by the server." />
        ) : (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
            {plugins.map((plugin) => (
              <div key={plugin.id} className={panelClass}>
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <h3 className="text-sm font-semibold text-slate-100">{plugin.name}</h3>
                    <p className="mt-1 break-all text-xs text-slate-500">{plugin.id}</p>
                  </div>
                  <span className={badgeClass}>{plugin.enabled ? 'Enabled' : 'Disabled'}</span>
                </div>
                <p className="mt-2 text-sm text-slate-300">{plugin.description}</p>
                <p className="mt-2 text-xs leading-5 text-slate-400">
                  Kind: {plugin.kind} · Permission: {plugin.permission} · Trust: {plugin.trust} ·
                  Configured: {plugin.configured ? 'Yes' : 'No'}
                </p>
                <button
                  type="button"
                  disabled={togglingId === plugin.id}
                  onClick={() => void handleTogglePlugin(plugin.id, plugin.enabled)}
                  className={`${secondaryButtonClass} mt-3`}
                >
                  {togglingId === plugin.id
                    ? 'Saving…'
                    : plugin.enabled
                      ? 'Disable'
                      : 'Enable'}
                </button>
              </div>
            ))}
          </div>
        )}
      </section>

      <section>
        <SectionHeading title="MCP servers" />
        {serversLoad.loading && !serversLoad.data ? (
          <LoadingPanel label="MCP servers" />
        ) : serversLoad.error && !serversLoad.data ? (
          <UnavailablePanel error={serversLoad.error} onRetry={serversLoad.reload} />
        ) : servers.length === 0 ? (
          <EmptyPanel text="No MCP servers returned by the server." />
        ) : (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
            {servers.map((server) => (
              <div key={server.name} className={panelClass}>
                <div className="flex items-start justify-between gap-2">
                  <h3 className="text-sm font-semibold text-slate-100">{server.name}</h3>
                  <span className={badgeClass}>{healthyLabel(server.healthy)}</span>
                </div>
                <p className="mt-2 text-sm text-slate-300">
                  Transport: {server.transport} · Enabled: {server.enabled ? 'Yes' : 'No'}
                </p>
                <p className="mt-1 break-words text-xs text-slate-400">{server.detail}</p>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className={panelClass}>
        <SectionHeading title="Add MCP server" />
        <form onSubmit={(e) => void handleAddServer(e)} className="space-y-3">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <label className="block">
              <span className={labelClass}>Name</span>
              <input
                className={`${inputClass} mt-1`}
                value={serverName}
                onChange={(e) => setServerName(e.target.value)}
              />
            </label>
            <label className="block">
              <span className={labelClass}>Command</span>
              <input
                className={`${inputClass} mt-1`}
                value={serverCommand}
                onChange={(e) => setServerCommand(e.target.value)}
              />
            </label>
            <label className="block">
              <span className={labelClass}>Args (comma-separated)</span>
              <input
                className={`${inputClass} mt-1`}
                value={serverArgs}
                onChange={(e) => setServerArgs(e.target.value)}
              />
            </label>
            <label className="block">
              <span className={labelClass}>URL</span>
              <input
                className={`${inputClass} mt-1`}
                value={serverUrl}
                onChange={(e) => setServerUrl(e.target.value)}
              />
            </label>
          </div>
          <label className="flex items-center gap-2 text-sm text-slate-300">
            <input
              type="checkbox"
              checked={serverConfirm}
              onChange={(e) => setServerConfirm(e.target.checked)}
              className="h-4 w-4 accent-cyan-400"
            />
            I confirm adding this MCP server
          </label>
          <button type="submit" disabled={serverPending} className={primaryButtonClass}>
            {serverPending ? 'Adding…' : 'Add MCP server'}
          </button>
        </form>
        {serverError && (
          <div className="mt-3">
            <ErrorNotice error={serverError} />
          </div>
        )}
        {serverMessage !== null && (
          <div className={`${panelClass} mt-3 border-cyan-400/30`}>
            <h4 className="mb-2 text-sm font-semibold text-slate-100">Server response</h4>
            <p className="whitespace-pre-wrap break-words text-sm text-slate-300">
              {serverMessage}
            </p>
          </div>
        )}
      </section>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Knowledge Vault
// ---------------------------------------------------------------------------

function VaultTab() {
  const [projectFilter, setProjectFilter] = useState('');
  const [appliedProject, setAppliedProject] = useState('');
  const documentsLoad = useLoad(() =>
    listVaultDocuments(appliedProject ? appliedProject : undefined),
  );
  const documents = documentsLoad.data?.documents ?? [];

  const [searchQuery, setSearchQuery] = useState('');
  const [searchProject, setSearchProject] = useState('');
  const [searchPending, setSearchPending] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [searchResults, setSearchResults] = useState<VaultSearchResult[] | null>(null);

  const [docTitle, setDocTitle] = useState('');
  const [docText, setDocText] = useState('');
  const [docProject, setDocProject] = useState('');
  const [docType, setDocType] = useState('');
  const [addPending, setAddPending] = useState(false);
  const [addError, setAddError] = useState<string | null>(null);
  const [addMessage, setAddMessage] = useState<string | null>(null);

  const [indexPathValue, setIndexPathValue] = useState('');
  const [indexProject, setIndexProject] = useState('');
  const [indexPending, setIndexPending] = useState(false);
  const [indexError, setIndexError] = useState<string | null>(null);
  const [indexMessage, setIndexMessage] = useState<string | null>(null);

  const [summaries, setSummaries] = useState<Record<string, string>>({});
  const [summarizingId, setSummarizingId] = useState<string | null>(null);
  const [summaryError, setSummaryError] = useState<string | null>(null);

  const handleApplyProject = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    setAppliedProject(projectFilter.trim());
    documentsLoad.reload();
  };

  const handleSearch = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    if (!searchQuery.trim()) {
      setSearchError('Enter a vault search query.');
      return;
    }
    setSearchPending(true);
    setSearchError(null);
    try {
      const response = await searchVault(
        searchQuery.trim(),
        searchProject.trim() ? searchProject.trim() : undefined,
      );
      setSearchResults(response.results);
    } catch (err) {
      setSearchError(errorText(err));
    } finally {
      setSearchPending(false);
    }
  };

  const handleAddDocument = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    setAddPending(true);
    setAddError(null);
    setAddMessage(null);
    try {
      const created = await addVaultDocument({
        title: docTitle.trim(),
        text: docText,
        project: docProject.trim(),
        doc_type: docType.trim(),
      });
      setAddMessage(`Created document ${created.id}`);
      documentsLoad.reload();
    } catch (err) {
      setAddError(errorText(err));
    } finally {
      setAddPending(false);
    }
  };

  const handleIndexPath = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    setIndexPending(true);
    setIndexError(null);
    setIndexMessage(null);
    try {
      const created = await indexVaultPath(indexPathValue.trim(), indexProject.trim());
      setIndexMessage(`Indexed document ${created.id}`);
      documentsLoad.reload();
    } catch (err) {
      setIndexError(errorText(err));
    } finally {
      setIndexPending(false);
    }
  };

  const handleSummarize = async (id: string): Promise<void> => {
    setSummarizingId(id);
    setSummaryError(null);
    try {
      const response = await summarizeVaultDocument(id);
      setSummaries((previous) => ({ ...previous, [id]: response.summary }));
    } catch (err) {
      setSummaryError(errorText(err));
    } finally {
      setSummarizingId(null);
    }
  };

  return (
    <div className="space-y-4">
      <section>
        <SectionHeading title="Documents">
          <form onSubmit={handleApplyProject} className="flex items-end gap-2">
            <label className="block">
              <span className={labelClass}>Project filter</span>
              <input
                className={`${inputClass} mt-1 w-44`}
                value={projectFilter}
                onChange={(e) => setProjectFilter(e.target.value)}
                placeholder="All projects"
              />
            </label>
            <button type="submit" className={secondaryButtonClass}>
              Apply
            </button>
          </form>
        </SectionHeading>
        {documentsLoad.loading && !documentsLoad.data ? (
          <LoadingPanel label="vault documents" />
        ) : documentsLoad.error && !documentsLoad.data ? (
          <UnavailablePanel error={documentsLoad.error} onRetry={documentsLoad.reload} />
        ) : documents.length === 0 ? (
          <EmptyPanel text="No vault documents returned by the server." />
        ) : (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
            {documents.map((documentItem) => (
              <div key={documentItem.id} className={panelClass}>
                <h3 className="break-words text-sm font-semibold text-slate-100">
                  {documentItem.title}
                </h3>
                <p className="mt-1 break-all text-xs text-slate-500">{documentItem.id}</p>
                <p className="mt-2 text-sm text-slate-300">
                  Project: {documentItem.project} · Type: {documentItem.doc_type}
                </p>
                <p className="mt-1 text-xs text-slate-400">
                  {documentItem.created_at} · {documentItem.chunk_count} chunk(s)
                </p>
                <button
                  type="button"
                  disabled={summarizingId === documentItem.id}
                  onClick={() => void handleSummarize(documentItem.id)}
                  className={`${secondaryButtonClass} mt-3`}
                >
                  {summarizingId === documentItem.id ? 'Summarizing…' : 'Summarize'}
                </button>
                {summaries[documentItem.id] && (
                  <p className="mt-3 whitespace-pre-wrap break-words rounded-lg border border-white/10 bg-black/40 p-3 text-sm text-slate-300">
                    {summaries[documentItem.id]}
                  </p>
                )}
              </div>
            ))}
          </div>
        )}
        {summaryError && (
          <div className="mt-3">
            <ErrorNotice error={summaryError} />
          </div>
        )}
      </section>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
        <section className={panelClass}>
          <h3 className="mb-3 text-sm font-semibold text-slate-100">Search vault</h3>
          <form onSubmit={(e) => void handleSearch(e)} className="space-y-3">
            <label className="block">
              <span className={labelClass}>Query</span>
              <input
                className={`${inputClass} mt-1`}
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
              />
            </label>
            <label className="block">
              <span className={labelClass}>Project (optional)</span>
              <input
                className={`${inputClass} mt-1`}
                value={searchProject}
                onChange={(e) => setSearchProject(e.target.value)}
              />
            </label>
            <button type="submit" disabled={searchPending} className={primaryButtonClass}>
              {searchPending ? 'Searching…' : 'Search'}
            </button>
          </form>
          {searchError && (
            <div className="mt-3">
              <ErrorNotice error={searchError} />
            </div>
          )}
          {searchResults !== null && (
            <div className="mt-3">
              {searchResults.length === 0 ? (
                <p className="text-sm text-slate-400">No vault results matched.</p>
              ) : (
                <ul className="space-y-3">
                  {searchResults.map((vaultResult, index) => (
                    <li
                      key={`${vaultResult.title}-${index}`}
                      className="rounded-lg border border-white/10 bg-black/40 p-3"
                    >
                      <p className="text-sm font-medium text-slate-100">{vaultResult.title}</p>
                      <p className="mt-1 break-words text-sm text-slate-300">
                        {vaultResult.snippet}
                      </p>
                      <p className="mt-1 text-xs text-slate-400">
                        Score: {displayValue(vaultResult.score)} · Project:{' '}
                        {vaultResult.project}
                      </p>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </section>

        <section className={panelClass}>
          <h3 className="mb-3 text-sm font-semibold text-slate-100">Add document</h3>
          <form onSubmit={(e) => void handleAddDocument(e)} className="space-y-3">
            <label className="block">
              <span className={labelClass}>Title</span>
              <input
                className={`${inputClass} mt-1`}
                value={docTitle}
                onChange={(e) => setDocTitle(e.target.value)}
              />
            </label>
            <label className="block">
              <span className={labelClass}>Text</span>
              <textarea
                className={`${inputClass} mt-1`}
                value={docText}
                onChange={(e) => setDocText(e.target.value)}
                rows={4}
              />
            </label>
            <label className="block">
              <span className={labelClass}>Project</span>
              <input
                className={`${inputClass} mt-1`}
                value={docProject}
                onChange={(e) => setDocProject(e.target.value)}
              />
            </label>
            <label className="block">
              <span className={labelClass}>Document type</span>
              <input
                className={`${inputClass} mt-1`}
                value={docType}
                onChange={(e) => setDocType(e.target.value)}
              />
            </label>
            <button type="submit" disabled={addPending} className={primaryButtonClass}>
              {addPending ? 'Adding…' : 'Add document'}
            </button>
          </form>
          {addError && (
            <div className="mt-3">
              <ErrorNotice error={addError} />
            </div>
          )}
          {addMessage && <p className="mt-3 text-sm text-cyan-300">{addMessage}</p>}
        </section>

        <section className={panelClass}>
          <h3 className="mb-3 text-sm font-semibold text-slate-100">Index a path</h3>
          <form onSubmit={(e) => void handleIndexPath(e)} className="space-y-3">
            <label className="block">
              <span className={labelClass}>Path</span>
              <input
                className={`${inputClass} mt-1`}
                value={indexPathValue}
                onChange={(e) => setIndexPathValue(e.target.value)}
                placeholder="Path on the ULTRON machine"
              />
            </label>
            <label className="block">
              <span className={labelClass}>Project</span>
              <input
                className={`${inputClass} mt-1`}
                value={indexProject}
                onChange={(e) => setIndexProject(e.target.value)}
              />
            </label>
            <button type="submit" disabled={indexPending} className={primaryButtonClass}>
              {indexPending ? 'Indexing…' : 'Index path'}
            </button>
          </form>
          {indexError && (
            <div className="mt-3">
              <ErrorNotice error={indexError} />
            </div>
          )}
          {indexMessage && <p className="mt-3 text-sm text-cyan-300">{indexMessage}</p>}
        </section>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Automation Centre
// ---------------------------------------------------------------------------

function AutomationTab() {
  const remindersLoad = useLoad(listReminders);
  const tasksLoad = useLoad(listTasks);

  const [reminderText, setReminderText] = useState('');
  const [reminderInMinutes, setReminderInMinutes] = useState('');
  const [reminderPending, setReminderPending] = useState(false);
  const [reminderError, setReminderError] = useState<string | null>(null);
  const [deletingReminderId, setDeletingReminderId] = useState<string | null>(null);
  const [deleteReminderError, setDeleteReminderError] = useState<string | null>(null);

  const [taskName, setTaskName] = useState('');
  const [taskPrompt, setTaskPrompt] = useState('');
  const [taskScheduleType, setTaskScheduleType] = useState('');
  const [taskScheduleValue, setTaskScheduleValue] = useState('');
  const [taskRequiresApproval, setTaskRequiresApproval] = useState(false);
  const [taskPending, setTaskPending] = useState(false);
  const [taskError, setTaskError] = useState<string | null>(null);
  const [taskMessage, setTaskMessage] = useState<string | null>(null);

  const [briefPending, setBriefPending] = useState(false);
  const [briefError, setBriefError] = useState<string | null>(null);
  const [brief, setBrief] = useState<string | null>(null);

  const handleAddReminder = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    if (!reminderText.trim()) {
      setReminderError('Enter reminder text.');
      return;
    }
    const minutes = Number.parseInt(reminderInMinutes.trim(), 10);
    if (!Number.isInteger(minutes)) {
      setReminderError('Enter reminder delay as a whole number of minutes.');
      return;
    }
    setReminderPending(true);
    setReminderError(null);
    try {
      await addReminder(reminderText.trim(), minutes);
      setReminderText('');
      setReminderInMinutes('');
      remindersLoad.reload();
    } catch (err) {
      setReminderError(errorText(err));
    } finally {
      setReminderPending(false);
    }
  };

  const handleDeleteReminder = async (id: string): Promise<void> => {
    setDeletingReminderId(id);
    setDeleteReminderError(null);
    try {
      await deleteReminder(id);
      remindersLoad.reload();
    } catch (err) {
      setDeleteReminderError(errorText(err));
    } finally {
      setDeletingReminderId(null);
    }
  };

  const handleCreateTask = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    setTaskPending(true);
    setTaskError(null);
    setTaskMessage(null);
    try {
      const created = await createTask({
        name: taskName.trim(),
        prompt: taskPrompt,
        schedule_type: taskScheduleType.trim(),
        schedule_value: taskScheduleValue.trim(),
        requires_approval: taskRequiresApproval,
      });
      setTaskMessage(
        created.id ? `Created task ${created.id}` : 'Task created on the server.',
      );
      tasksLoad.reload();
    } catch (err) {
      setTaskError(errorText(err));
    } finally {
      setTaskPending(false);
    }
  };

  const handleMorningBrief = async (): Promise<void> => {
    setBriefPending(true);
    setBriefError(null);
    try {
      const response = await morningBrief();
      setBrief(response.brief);
    } catch (err) {
      setBriefError(errorText(err));
    } finally {
      setBriefPending(false);
    }
  };

  const reminders = remindersLoad.data?.reminders ?? [];
  const tasks = tasksLoad.data?.tasks ?? [];

  return (
    <div className="space-y-4">
      <section className={panelClass}>
        <SectionHeading title="Morning brief" />
        <button
          type="button"
          disabled={briefPending}
          onClick={() => void handleMorningBrief()}
          className={primaryButtonClass}
        >
          {briefPending ? 'Loading brief…' : 'Get morning brief'}
        </button>
        {briefError && (
          <div className="mt-3">
            <ErrorNotice error={briefError} />
          </div>
        )}
        {brief !== null && (
          <pre className={`${preClass} mt-3`}>{brief}</pre>
        )}
        {brief === null && !briefError && (
          <p className="mt-3 text-sm text-slate-400">
            No morning brief loaded yet.
          </p>
        )}
      </section>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
        <section className={panelClass}>
          <h3 className="mb-3 text-sm font-semibold text-slate-100">Reminders</h3>
          {remindersLoad.loading && !remindersLoad.data ? (
            <LoadingPanel label="reminders" />
          ) : remindersLoad.error && !remindersLoad.data ? (
            <UnavailablePanel error={remindersLoad.error} onRetry={remindersLoad.reload} />
          ) : reminders.length === 0 ? (
            <EmptyPanel text="No reminders returned by the server." />
          ) : (
            <ul className="space-y-2">
              {reminders.map((reminder) => (
                <li
                  key={reminder.id}
                  className="rounded-lg border border-white/10 bg-black/40 p-3"
                >
                  <p className="break-words text-sm text-slate-200">{reminder.text}</p>
                  <p className="mt-1 text-xs text-slate-400">{reminder.due_at}</p>
                  <button
                    type="button"
                    disabled={deletingReminderId === reminder.id}
                    onClick={() => void handleDeleteReminder(reminder.id)}
                    className={`${secondaryButtonClass} mt-2`}
                  >
                    {deletingReminderId === reminder.id ? 'Deleting…' : 'Delete'}
                  </button>
                </li>
              ))}
            </ul>
          )}
          {deleteReminderError && (
            <div className="mt-3">
              <ErrorNotice error={deleteReminderError} />
            </div>
          )}
          <form onSubmit={(e) => void handleAddReminder(e)} className="mt-4 space-y-3">
            <label className="block">
              <span className={labelClass}>Reminder text</span>
              <input
                className={`${inputClass} mt-1`}
                value={reminderText}
                onChange={(e) => setReminderText(e.target.value)}
              />
            </label>
            <label className="block">
              <span className={labelClass}>In minutes</span>
              <input
                className={`${inputClass} mt-1`}
                type="number"
                value={reminderInMinutes}
                onChange={(e) => setReminderInMinutes(e.target.value)}
              />
            </label>
            <button type="submit" disabled={reminderPending} className={primaryButtonClass}>
              {reminderPending ? 'Adding…' : 'Add reminder'}
            </button>
          </form>
          {reminderError && (
            <div className="mt-3">
              <ErrorNotice error={reminderError} />
            </div>
          )}
        </section>

        <section className={panelClass}>
          <h3 className="mb-3 text-sm font-semibold text-slate-100">Create task</h3>
          <form onSubmit={(e) => void handleCreateTask(e)} className="space-y-3">
            <label className="block">
              <span className={labelClass}>Name</span>
              <input
                className={`${inputClass} mt-1`}
                value={taskName}
                onChange={(e) => setTaskName(e.target.value)}
              />
            </label>
            <label className="block">
              <span className={labelClass}>Prompt</span>
              <textarea
                className={`${inputClass} mt-1`}
                value={taskPrompt}
                onChange={(e) => setTaskPrompt(e.target.value)}
                rows={3}
              />
            </label>
            <label className="block">
              <span className={labelClass}>Schedule type</span>
              <input
                className={`${inputClass} mt-1`}
                value={taskScheduleType}
                onChange={(e) => setTaskScheduleType(e.target.value)}
              />
            </label>
            <label className="block">
              <span className={labelClass}>Schedule value</span>
              <input
                className={`${inputClass} mt-1`}
                value={taskScheduleValue}
                onChange={(e) => setTaskScheduleValue(e.target.value)}
              />
            </label>
            <label className="flex items-center gap-2 text-sm text-slate-300">
              <input
                type="checkbox"
                checked={taskRequiresApproval}
                onChange={(e) => setTaskRequiresApproval(e.target.checked)}
                className="h-4 w-4 accent-cyan-400"
              />
              Requires approval
            </label>
            <button type="submit" disabled={taskPending} className={primaryButtonClass}>
              {taskPending ? 'Creating…' : 'Create task'}
            </button>
          </form>
          {taskError && (
            <div className="mt-3">
              <ErrorNotice error={taskError} />
            </div>
          )}
          {taskMessage && <p className="mt-3 text-sm text-cyan-300">{taskMessage}</p>}
        </section>

        <section className={panelClass}>
          <h3 className="mb-3 text-sm font-semibold text-slate-100">Tasks</h3>
          {tasksLoad.loading && !tasksLoad.data ? (
            <LoadingPanel label="automation tasks" />
          ) : tasksLoad.error && !tasksLoad.data ? (
            <UnavailablePanel error={tasksLoad.error} onRetry={tasksLoad.reload} />
          ) : tasks.length === 0 ? (
            <EmptyPanel text="No tasks returned by the server." />
          ) : (
            <div className="space-y-3">
              {tasks.map((task, index) => (
                <div
                  key={task.id ?? `task-${index}`}
                  className="rounded-lg border border-white/10 bg-black/40 p-3"
                >
                  <p className="mb-2 text-sm font-medium text-slate-100">
                    {task.name ?? task.id ?? `Task ${index + 1}`}
                  </p>
                  <pre className={preClass}>{JSON.stringify(task, null, 2)}</pre>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Memory Manager
// ---------------------------------------------------------------------------

function MemoryTab() {
  const [scopeFilter, setScopeFilter] = useState('');
  const [projectFilter, setProjectFilter] = useState('');
  const [appliedScope, setAppliedScope] = useState('');
  const [appliedProject, setAppliedProject] = useState('');
  const memoriesLoad = useLoad(() =>
    listMemories({
      scope: appliedScope ? appliedScope : undefined,
      project: appliedProject ? appliedProject : undefined,
    }),
  );
  const memories = memoriesLoad.data?.memories ?? [];

  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const [memoryText, setMemoryText] = useState('');
  const [memoryScope, setMemoryScope] = useState('');
  const [memoryProject, setMemoryProject] = useState('');
  const [addPending, setAddPending] = useState(false);
  const [addError, setAddError] = useState<string | null>(null);

  const [searchQuery, setSearchQuery] = useState('');
  const [searchPending, setSearchPending] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [searchResults, setSearchResults] = useState<Array<Record<string, unknown>> | null>(null);

  const handleApplyFilters = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    setAppliedScope(scopeFilter.trim());
    setAppliedProject(projectFilter.trim());
    memoriesLoad.reload();
  };

  const handleDelete = async (id: string): Promise<void> => {
    setDeletingId(id);
    setDeleteError(null);
    try {
      await deleteMemory(id);
      memoriesLoad.reload();
    } catch (err) {
      setDeleteError(errorText(err));
    } finally {
      setDeletingId(null);
    }
  };

  const handleAdd = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    if (!memoryText.trim()) {
      setAddError('Enter memory text.');
      return;
    }
    setAddPending(true);
    setAddError(null);
    try {
      await addMemory({
        text: memoryText.trim(),
        scope: memoryScope.trim(),
        project: memoryProject.trim(),
      });
      setMemoryText('');
      memoriesLoad.reload();
    } catch (err) {
      setAddError(errorText(err));
    } finally {
      setAddPending(false);
    }
  };

  const handleSearch = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    if (!searchQuery.trim()) {
      setSearchError('Enter a memory search query.');
      return;
    }
    setSearchPending(true);
    setSearchError(null);
    try {
      const response = await searchMemories(searchQuery.trim());
      setSearchResults(response.results);
    } catch (err) {
      setSearchError(errorText(err));
    } finally {
      setSearchPending(false);
    }
  };

  return (
    <div className="space-y-4">
      <section>
        <SectionHeading title="Memories">
          <form onSubmit={handleApplyFilters} className="flex flex-wrap items-end gap-2">
            <label className="block">
              <span className={labelClass}>Scope</span>
              <input
                className={`${inputClass} mt-1 w-40`}
                value={scopeFilter}
                onChange={(e) => setScopeFilter(e.target.value)}
              />
            </label>
            <label className="block">
              <span className={labelClass}>Project</span>
              <input
                className={`${inputClass} mt-1 w-40`}
                value={projectFilter}
                onChange={(e) => setProjectFilter(e.target.value)}
              />
            </label>
            <button type="submit" className={secondaryButtonClass}>
              Apply
            </button>
          </form>
        </SectionHeading>
        {deleteError && (
          <div className="mb-3">
            <ErrorNotice error={deleteError} />
          </div>
        )}
        {memoriesLoad.loading && !memoriesLoad.data ? (
          <LoadingPanel label="memories" />
        ) : memoriesLoad.error && !memoriesLoad.data ? (
          <UnavailablePanel error={memoriesLoad.error} onRetry={memoriesLoad.reload} />
        ) : memories.length === 0 ? (
          <EmptyPanel text="No memories returned by the server." />
        ) : (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
            {memories.map((memory) => (
              <div key={memory.id} className={panelClass}>
                <p className="break-words text-sm text-slate-200">{memory.text}</p>
                <p className="mt-2 text-xs leading-5 text-slate-400">
                  Scope: {memory.scope} · Project: {memory.project} · Kind: {memory.kind}
                </p>
                <p className="mt-1 text-xs text-slate-500">
                  {memory.created_at} · <span className="break-all">{memory.id}</span>
                </p>
                <button
                  type="button"
                  disabled={deletingId === memory.id}
                  onClick={() => void handleDelete(memory.id)}
                  className={`${secondaryButtonClass} mt-3`}
                >
                  {deletingId === memory.id ? 'Deleting…' : 'Delete'}
                </button>
              </div>
            ))}
          </div>
        )}
      </section>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
        <section className={panelClass}>
          <h3 className="mb-3 text-sm font-semibold text-slate-100">Add memory</h3>
          <form onSubmit={(e) => void handleAdd(e)} className="space-y-3">
            <label className="block">
              <span className={labelClass}>Text</span>
              <textarea
                className={`${inputClass} mt-1`}
                value={memoryText}
                onChange={(e) => setMemoryText(e.target.value)}
                rows={3}
              />
            </label>
            <label className="block">
              <span className={labelClass}>Scope</span>
              <input
                className={`${inputClass} mt-1`}
                value={memoryScope}
                onChange={(e) => setMemoryScope(e.target.value)}
              />
            </label>
            <label className="block">
              <span className={labelClass}>Project</span>
              <input
                className={`${inputClass} mt-1`}
                value={memoryProject}
                onChange={(e) => setMemoryProject(e.target.value)}
              />
            </label>
            <button type="submit" disabled={addPending} className={primaryButtonClass}>
              {addPending ? 'Adding…' : 'Add memory'}
            </button>
          </form>
          {addError && (
            <div className="mt-3">
              <ErrorNotice error={addError} />
            </div>
          )}
        </section>

        <section className={panelClass}>
          <h3 className="mb-3 text-sm font-semibold text-slate-100">Search memories</h3>
          <form onSubmit={(e) => void handleSearch(e)} className="space-y-3">
            <label className="block">
              <span className={labelClass}>Query</span>
              <input
                className={`${inputClass} mt-1`}
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
              />
            </label>
            <button type="submit" disabled={searchPending} className={primaryButtonClass}>
              {searchPending ? 'Searching…' : 'Search'}
            </button>
          </form>
          {searchError && (
            <div className="mt-3">
              <ErrorNotice error={searchError} />
            </div>
          )}
          {searchResults !== null && (
            <div className="mt-3">
              {searchResults.length === 0 ? (
                <p className="text-sm text-slate-400">No memory results matched.</p>
              ) : (
                <ul className="space-y-2">
                  {searchResults.map((searchResult, index) => {
                    const textField = searchResult.text ?? searchResult.content;
                    return (
                      <li
                        key={index}
                        className="rounded-lg border border-white/10 bg-black/40 p-3"
                      >
                        <p className="break-words text-sm text-slate-200">
                          {typeof textField === 'string' && textField !== ''
                            ? textField
                            : displayValue(searchResult)}
                        </p>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Security Dashboard
// ---------------------------------------------------------------------------

function SecurityTab() {
  const auditLoad = useLoad(() => getAuditLog(50));
  const actions = auditLoad.data?.actions ?? [];

  const columns: string[] = [];
  for (const action of actions) {
    for (const key of Object.keys(action)) {
      if (!columns.includes(key)) columns.push(key);
    }
  }

  return (
    <div className="space-y-4">
      <SectionHeading title="Security audit log">
        <button type="button" onClick={auditLoad.reload} className={secondaryButtonClass}>
          Refresh
        </button>
      </SectionHeading>
      {auditLoad.loading && !auditLoad.data ? (
        <LoadingPanel label="security audit log" />
      ) : auditLoad.error && !auditLoad.data ? (
        <UnavailablePanel error={auditLoad.error} onRetry={auditLoad.reload} />
      ) : actions.length === 0 ? (
        <EmptyPanel text="No audit actions returned by the server." />
      ) : (
        <section className={`${panelClass} overflow-x-auto p-0`}>
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-white/10">
                {columns.map((column) => (
                  <th key={column} className="px-4 py-3 text-xs font-semibold text-slate-300">
                    {column}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {actions.map((action, rowIndex) => (
                <tr key={rowIndex} className="border-b border-white/5 align-top">
                  {columns.map((column) => (
                    <td
                      key={column}
                      className="max-w-xs break-words px-4 py-2 text-slate-300"
                    >
                      {displayValue(action[column])}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Devices & Sync
// ---------------------------------------------------------------------------

function DevicesTab() {
  const devicesLoad = useLoad(listDevices);
  const devices = devicesLoad.data?.devices ?? [];

  const [deviceName, setDeviceName] = useState('');
  const [deviceKind, setDeviceKind] = useState('');
  const [registerPending, setRegisterPending] = useState(false);
  const [registerError, setRegisterError] = useState<string | null>(null);
  const [registered, setRegistered] = useState<RegisterDeviceResponse | null>(null);
  const [copyMessage, setCopyMessage] = useState<string | null>(null);

  const [revokingId, setRevokingId] = useState<string | null>(null);
  const [revokeError, setRevokeError] = useState<string | null>(null);

  const handleRegister = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    if (!deviceName.trim()) {
      setRegisterError('Enter a device name.');
      return;
    }
    setRegisterPending(true);
    setRegisterError(null);
    setCopyMessage(null);
    try {
      const response = await registerDevice({
        name: deviceName.trim(),
        kind: deviceKind.trim(),
      });
      setRegistered(response);
      devicesLoad.reload();
    } catch (err) {
      setRegisterError(errorText(err));
    } finally {
      setRegisterPending(false);
    }
  };

  const handleCopyToken = async (): Promise<void> => {
    if (!registered) return;
    try {
      await navigator.clipboard.writeText(registered.token);
      setCopyMessage('Token copied to the clipboard.');
    } catch (err) {
      setCopyMessage(`Could not copy automatically: ${errorText(err)}`);
    }
  };

  const handleRevoke = async (id: string): Promise<void> => {
    setRevokingId(id);
    setRevokeError(null);
    try {
      await revokeDevice(id);
      devicesLoad.reload();
    } catch (err) {
      setRevokeError(errorText(err));
    } finally {
      setRevokingId(null);
    }
  };

  return (
    <div className="space-y-4">
      <section>
        <SectionHeading title="Devices" />
        {revokeError && (
          <div className="mb-3">
            <ErrorNotice error={revokeError} />
          </div>
        )}
        {devicesLoad.loading && !devicesLoad.data ? (
          <LoadingPanel label="devices" />
        ) : devicesLoad.error && !devicesLoad.data ? (
          <UnavailablePanel error={devicesLoad.error} onRetry={devicesLoad.reload} />
        ) : devices.length === 0 ? (
          <EmptyPanel text="No devices returned by the server." />
        ) : (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
            {devices.map((device) => (
              <div key={device.id} className={panelClass}>
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <h3 className="text-sm font-semibold text-slate-100">{device.name}</h3>
                    <p className="mt-1 break-all text-xs text-slate-500">{device.id}</p>
                  </div>
                  <span className={badgeClass}>{device.revoked ? 'Revoked' : 'Active'}</span>
                </div>
                <p className="mt-2 text-sm text-slate-300">Kind: {device.kind}</p>
                <p className="mt-1 text-xs leading-5 text-slate-400">
                  Created: {device.created_at} · Last seen:{' '}
                  {device.last_seen_at ?? 'Unknown'}
                </p>
                {!device.revoked && (
                  <button
                    type="button"
                    disabled={revokingId === device.id}
                    onClick={() => void handleRevoke(device.id)}
                    className={`${secondaryButtonClass} mt-3`}
                  >
                    {revokingId === device.id ? 'Revoking…' : 'Revoke'}
                  </button>
                )}
              </div>
            ))}
          </div>
        )}
      </section>

      <section className={panelClass}>
        <SectionHeading title="Register device" />
        <form onSubmit={(e) => void handleRegister(e)} className="space-y-3">
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <label className="block">
              <span className={labelClass}>Name</span>
              <input
                className={`${inputClass} mt-1`}
                value={deviceName}
                onChange={(e) => setDeviceName(e.target.value)}
              />
            </label>
            <label className="block">
              <span className={labelClass}>Kind</span>
              <input
                className={`${inputClass} mt-1`}
                value={deviceKind}
                onChange={(e) => setDeviceKind(e.target.value)}
                placeholder="Device kind"
              />
            </label>
          </div>
          <button type="submit" disabled={registerPending} className={primaryButtonClass}>
            {registerPending ? 'Registering…' : 'Register device'}
          </button>
        </form>
        {registerError && (
          <div className="mt-3">
            <ErrorNotice error={registerError} />
          </div>
        )}
        {registered && (
          <div
            className="mt-4 rounded-xl border border-red-400/40 bg-red-950/30 p-4"
            role="alert"
          >
            <h4 className="text-sm font-semibold text-red-200">Device token</h4>
            <p className="mt-2 text-sm text-red-100">
              Copy this token now — it is shown only once and will not be shown again.
              Store it somewhere safe and do not share it.
            </p>
            <pre className={`${preClass} mt-3`}>{registered.token}</pre>
            <div className="mt-3 flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => void handleCopyToken()}
                className={secondaryButtonClass}
              >
                Copy token
              </button>
              <button
                type="button"
                onClick={() => {
                  setRegistered(null);
                  setCopyMessage(null);
                }}
                className={secondaryButtonClass}
              >
                Dismiss
              </button>
            </div>
            {copyMessage && <p className="mt-2 text-sm text-slate-300">{copyMessage}</p>}
          </div>
        )}
      </section>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Page shell + tabs
// ---------------------------------------------------------------------------

const TABS = [
  { id: 'mission-control', label: 'Mission Control' },
  { id: 'intelligence', label: 'Intelligence' },
  { id: 'providers', label: 'Providers' },
  { id: 'osint', label: 'OSINT Centre' },
  { id: 'research', label: 'Research Centre' },
  { id: 'plugins', label: 'Plugin & MCP Centre' },
  { id: 'vault', label: 'Knowledge Vault' },
  { id: 'automation', label: 'Automation Centre' },
  { id: 'memory', label: 'Memory Manager' },
  { id: 'security', label: 'Security Dashboard' },
  { id: 'devices', label: 'Devices & Sync' },
] as const;

type TabId = (typeof TABS)[number]['id'];

function isTabId(value: string | null): value is TabId {
  return TABS.some((tab) => tab.id === value);
}

export default function CentresPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const tabParam = searchParams.get('tab');
  const activeTab: TabId = isTabId(tabParam) ? tabParam : 'mission-control';

  const selectTab = (id: TabId): void => {
    setSearchParams({ tab: id });
  };

  return (
    <div className="flex-1 overflow-y-auto bg-[#05080f] text-slate-200">
      <div className="mx-auto max-w-6xl px-4 py-6 md:px-6">
        <header className="mb-6 flex items-center gap-4">
          <div
            aria-hidden="true"
            className="h-14 w-14 shrink-0 animate-pulse rounded-full"
            style={{
              background:
                'radial-gradient(circle at 35% 35%, #a5f3fc 0%, #22d3ee 35%, #0369a1 70%, #05080f 100%)',
              boxShadow: '0 0 32px rgba(34, 211, 238, 0.55)',
            }}
          />
          <div>
            <h1 className="text-2xl font-bold tracking-widest text-slate-100">ULTRON</h1>
            <p className="text-sm text-cyan-300">Mission Control</p>
          </div>
        </header>

        <nav
          aria-label="ULTRON centres"
          className="mb-6 flex gap-2 overflow-x-auto whitespace-nowrap pb-2"
        >
          {TABS.map((tab) => {
            const isActive = tab.id === activeTab;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={isActive}
                onClick={() => selectTab(tab.id)}
                className={
                  isActive
                    ? 'rounded-lg bg-cyan-400 px-4 py-2 text-sm font-medium text-slate-950 cursor-pointer'
                    : 'rounded-lg border border-white/10 bg-slate-950 px-4 py-2 text-sm text-slate-300 hover:bg-white/10 cursor-pointer'
                }
              >
                {tab.label}
              </button>
            );
          })}
        </nav>

        {activeTab === 'mission-control' && <MissionControlTab />}
        {activeTab === 'intelligence' && <IntelligenceTab />}
        {activeTab === 'providers' && <ProvidersTab />}
        {activeTab === 'osint' && <OsintTab />}
        {activeTab === 'research' && <ResearchTab />}
        {activeTab === 'plugins' && <PluginMcpTab />}
        {activeTab === 'vault' && <VaultTab />}
        {activeTab === 'automation' && <AutomationTab />}
        {activeTab === 'memory' && <MemoryTab />}
        {activeTab === 'security' && <SecurityTab />}
        {activeTab === 'devices' && <DevicesTab />}
      </div>
    </div>
  );
}
