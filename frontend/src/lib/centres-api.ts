import { apiFetch } from './api';

// ---------------------------------------------------------------------------
// Typed wrappers for the ULTRON centres backend contract.
// Every helper goes through apiFetch (base URL + Bearer auth) and throws an
// Error carrying the HTTP status and the raw response body on failure, so
// the UI can show the real backend error instead of a generic message.
// ---------------------------------------------------------------------------

async function requestJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = {
    ...((init.headers as Record<string, string> | undefined) ?? {}),
  };
  if (init.body !== undefined && headers['Content-Type'] === undefined) {
    headers['Content-Type'] = 'application/json';
  }
  const res = await apiFetch(path, { ...init, headers });
  if (!res.ok) {
    const bodyText = await res.text().catch(() => res.statusText);
    throw new Error(
      bodyText
        ? `${path} failed (${res.status}): ${bodyText}`
        : `${path} failed (${res.status})`,
    );
  }
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  if (!text) return undefined as T;
  return JSON.parse(text) as T;
}

function getJson<T>(path: string): Promise<T> {
  return requestJson<T>(path);
}

function postJson<T>(path: string, body: unknown): Promise<T> {
  return requestJson<T>(path, { method: 'POST', body: JSON.stringify(body) });
}

function putJson<T>(path: string, body: unknown): Promise<T> {
  return requestJson<T>(path, { method: 'PUT', body: JSON.stringify(body) });
}

function deleteJson<T>(path: string): Promise<T> {
  return requestJson<T>(path, { method: 'DELETE' });
}

// ---------------------------------------------------------------------------
// Centres overview
// ---------------------------------------------------------------------------

export interface ProviderStats {
  calls: number;
  successes: number;
  failures: number;
  avg_latency_ms: number;
}

export interface Provider {
  id: string;
  label: string;
  configured: boolean;
  local: boolean;
  env_key: string | null;
  models: string[];
  stats: ProviderStats;
}

export interface CentresOverview {
  health: { status: string };
  info: unknown;
  hybrid: unknown;
  approvals_pending: number;
  providers: Provider[];
  devices: unknown[];
  automation: { reminders: number; tasks: number };
}

export function getOverview(): Promise<CentresOverview> {
  return getJson<CentresOverview>('/v1/centres/overview');
}

// ---------------------------------------------------------------------------
// Hybrid routing / intelligence / providers / status
// ---------------------------------------------------------------------------

export interface HybridMode {
  id: string;
  label: string;
  description: string;
  local_only: boolean;
  cloud_only: boolean;
  agent: boolean;
  tier: string;
}

export interface HybridModesResponse {
  modes: HybridMode[];
}

export function getModes(): Promise<HybridModesResponse> {
  return getJson<HybridModesResponse>('/v1/hybrid/modes');
}

export interface RoutingPlanInput {
  text: string;
  mode?: string;
  task_kind?: string;
}

export interface RoutingCandidate {
  engine: string;
  model: string;
  provider: string;
  local: boolean;
}

export interface RoutingPlan {
  mode: string;
  distribution: unknown;
  tier: string;
  complexity_score: number;
  candidates: RoutingCandidate[];
  rationale: string[];
  private: boolean;
}

export function planRouting(input: RoutingPlanInput): Promise<RoutingPlan> {
  return postJson<RoutingPlan>('/v1/hybrid/routing/plan', input);
}

export interface HybridProvidersResponse {
  providers: Provider[];
  local_only: boolean;
}

export function getProviders(): Promise<HybridProvidersResponse> {
  return getJson<HybridProvidersResponse>('/v1/hybrid/providers');
}

export interface OmnirouteStatus {
  reachable: boolean | null;
  [key: string]: unknown;
}

export interface OllamaStatus {
  reachable: boolean | null;
  models: string[];
  [key: string]: unknown;
}

export interface HybridStatus {
  cloud_core: unknown;
  windows_node: unknown;
  selected: unknown;
  omniroute: OmnirouteStatus;
  ollama: OllamaStatus;
  local_only: boolean;
}

export function getHybridStatus(): Promise<HybridStatus> {
  return getJson<HybridStatus>('/v1/hybrid/status');
}

// ---------------------------------------------------------------------------
// OSINT
// ---------------------------------------------------------------------------

export interface OsintInvestigateInput {
  target: string;
  kind: string;
}

export type OsintInvestigation = Record<string, unknown>;

export function investigateOsint(
  input: OsintInvestigateInput,
): Promise<OsintInvestigation> {
  return postJson<OsintInvestigation>('/v1/osint/investigate', input);
}

export interface OsintInvestigationSummary {
  id: string;
  kind: string;
  target: string;
  overall_confidence: number;
  created_at: string;
}

export interface OsintInvestigationsResponse {
  investigations: OsintInvestigationSummary[];
}

export function listInvestigations(limit = 20): Promise<OsintInvestigationsResponse> {
  return getJson<OsintInvestigationsResponse>(
    `/v1/osint/investigations?limit=${encodeURIComponent(String(limit))}`,
  );
}

export interface OsintReportResponse {
  markdown: string;
}

export function getInvestigationReport(id: string): Promise<OsintReportResponse> {
  return getJson<OsintReportResponse>(
    `/v1/osint/investigations/${encodeURIComponent(id)}/report`,
  );
}

// ---------------------------------------------------------------------------
// Deep research
// ---------------------------------------------------------------------------

export interface ResearchSource {
  ref: string;
  title: string;
  url: string;
}

export interface DeepResearchResult {
  query: string;
  report_markdown: string;
  sources: ResearchSource[];
  claims: unknown[];
  contradictions: unknown[];
}

export interface DeepResearchInput {
  query: string;
  max_sources?: number;
}

export function deepResearch(input: DeepResearchInput): Promise<DeepResearchResult> {
  return postJson<DeepResearchResult>('/v1/research/deep', input);
}

// ---------------------------------------------------------------------------
// Plugins and MCP servers
// ---------------------------------------------------------------------------

export interface Plugin {
  id: string;
  kind: string;
  name: string;
  description: string;
  enabled: boolean;
  permission: string;
  configured: boolean;
  trust: string;
}

export interface PluginsResponse {
  plugins: Plugin[];
}

export function listPlugins(): Promise<PluginsResponse> {
  return getJson<PluginsResponse>('/v1/plugins');
}

export function setPluginEnabled(id: string, enabled: boolean): Promise<Record<string, unknown>> {
  return putJson<Record<string, unknown>>(
    `/v1/plugins/${encodeURIComponent(id)}/state`,
    { enabled },
  );
}

export interface McpServer {
  name: string;
  transport: string;
  enabled: boolean;
  healthy: boolean | null;
  detail: string;
}

export interface McpServersResponse {
  servers: McpServer[];
}

export function listMcpServers(): Promise<McpServersResponse> {
  return getJson<McpServersResponse>('/v1/mcp/servers');
}

export interface AddMcpServerInput {
  name: string;
  command: string;
  args: string[];
  url: string;
  confirm: true;
}

export function addMcpServer(input: AddMcpServerInput): Promise<unknown> {
  return postJson<unknown>('/v1/mcp/servers', input);
}

// ---------------------------------------------------------------------------
// Knowledge vault
// ---------------------------------------------------------------------------

export interface VaultDocument {
  id: string;
  title: string;
  project: string;
  doc_type: string;
  created_at: string;
  chunk_count: number;
}

export interface VaultDocumentsResponse {
  documents: VaultDocument[];
}

export function listVaultDocuments(project?: string): Promise<VaultDocumentsResponse> {
  const qs = project ? `?project=${encodeURIComponent(project)}` : '';
  return getJson<VaultDocumentsResponse>(`/v1/vault/documents${qs}`);
}

export interface VaultSearchResult {
  title: string;
  snippet: string;
  score: number;
  project: string;
}

export interface VaultSearchResponse {
  results: VaultSearchResult[];
}

export function searchVault(query: string, project?: string): Promise<VaultSearchResponse> {
  const body: { query: string; project?: string } = { query };
  if (project) body.project = project;
  return postJson<VaultSearchResponse>('/v1/vault/search', body);
}

export interface VaultDocumentInput {
  title: string;
  text: string;
  project: string;
  doc_type: string;
}

export interface VaultCreatedResponse {
  id: string;
}

export function addVaultDocument(input: VaultDocumentInput): Promise<VaultCreatedResponse> {
  return postJson<VaultCreatedResponse>('/v1/vault/documents', input);
}

export function indexVaultPath(path: string, project: string): Promise<VaultCreatedResponse> {
  return postJson<VaultCreatedResponse>('/v1/vault/index-path', { path, project });
}

export interface VaultSummarizeResponse {
  summary: string;
}

export function summarizeVaultDocument(id: string): Promise<VaultSummarizeResponse> {
  return postJson<VaultSummarizeResponse>(
    `/v1/vault/documents/${encodeURIComponent(id)}/summarize`,
    {},
  );
}

// ---------------------------------------------------------------------------
// Automation
// ---------------------------------------------------------------------------

export interface Reminder {
  id: string;
  text: string;
  due_at: string;
}

export interface RemindersResponse {
  reminders: Reminder[];
}

export function listReminders(): Promise<RemindersResponse> {
  return getJson<RemindersResponse>('/v1/automation/reminders');
}

export function addReminder(text: string, inMinutes: number): Promise<Reminder> {
  return postJson<Reminder>('/v1/automation/reminders', {
    text,
    in_minutes: inMinutes,
  });
}

export function deleteReminder(id: string): Promise<unknown> {
  return deleteJson<unknown>(`/v1/automation/reminders/${encodeURIComponent(id)}`);
}

export interface AutomationTask {
  id?: string;
  name?: string;
  prompt?: string;
  schedule_type?: string;
  schedule_value?: unknown;
  requires_approval?: boolean;
  [key: string]: unknown;
}

export interface AutomationTasksResponse {
  tasks: AutomationTask[];
}

export function listTasks(): Promise<AutomationTasksResponse> {
  return getJson<AutomationTasksResponse>('/v1/automation/tasks');
}

export interface CreateTaskInput {
  name: string;
  prompt: string;
  schedule_type: string;
  schedule_value: string;
  requires_approval: boolean;
}

export function createTask(input: CreateTaskInput): Promise<AutomationTask> {
  return postJson<AutomationTask>('/v1/automation/tasks', input);
}

export interface MorningBriefResponse {
  brief: string;
}

export function morningBrief(): Promise<MorningBriefResponse> {
  return postJson<MorningBriefResponse>('/v1/automation/morning-brief', {});
}

// ---------------------------------------------------------------------------
// Unified memory
// ---------------------------------------------------------------------------

export interface MemoryEntry {
  id: string;
  text: string;
  scope: string;
  project: string;
  kind: string;
  created_at: string;
}

export interface MemoriesResponse {
  memories: MemoryEntry[];
}

export interface ListMemoriesParams {
  scope?: string;
  project?: string;
}

export function listMemories(params: ListMemoriesParams = {}): Promise<MemoriesResponse> {
  const qs = new URLSearchParams();
  if (params.scope) qs.set('scope', params.scope);
  if (params.project) qs.set('project', params.project);
  const suffix = qs.toString();
  return getJson<MemoriesResponse>(`/v1/memory/unified${suffix ? `?${suffix}` : ''}`);
}

export interface AddMemoryInput {
  text: string;
  scope: string;
  project: string;
}

export function addMemory(input: AddMemoryInput): Promise<MemoryEntry> {
  return postJson<MemoryEntry>('/v1/memory/unified', input);
}

export function deleteMemory(id: string): Promise<unknown> {
  return deleteJson<unknown>(`/v1/memory/unified/${encodeURIComponent(id)}`);
}

export interface MemorySearchResponse {
  results: Array<Record<string, unknown>>;
}

export function searchMemories(query: string): Promise<MemorySearchResponse> {
  return postJson<MemorySearchResponse>('/v1/memory/unified/search', { query });
}

// ---------------------------------------------------------------------------
// Security audit
// ---------------------------------------------------------------------------

export type AuditAction = Record<string, unknown>;

export interface AuditLogResponse {
  actions: AuditAction[];
}

export function getAuditLog(limit = 50): Promise<AuditLogResponse> {
  return getJson<AuditLogResponse>(
    `/v1/security/audit?limit=${encodeURIComponent(String(limit))}`,
  );
}

// ---------------------------------------------------------------------------
// Devices
// ---------------------------------------------------------------------------

export interface Device {
  id: string;
  name: string;
  kind: string;
  created_at: string;
  last_seen_at: string | null;
  revoked: boolean;
}

export interface DevicesResponse {
  devices: Device[];
}

export function listDevices(): Promise<DevicesResponse> {
  return getJson<DevicesResponse>('/v1/hybrid/devices');
}

export interface RegisterDeviceInput {
  name: string;
  kind: string;
}

export interface RegisterDeviceResponse {
  device: Device;
  token: string;
}

export function registerDevice(input: RegisterDeviceInput): Promise<RegisterDeviceResponse> {
  return postJson<RegisterDeviceResponse>('/v1/hybrid/devices', input);
}

export function revokeDevice(id: string): Promise<unknown> {
  return deleteJson<unknown>(`/v1/hybrid/devices/${encodeURIComponent(id)}`);
}
