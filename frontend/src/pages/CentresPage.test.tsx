import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../lib/centres-api', () => ({
  getOverview: vi.fn(async () => ({
    health: { status: 'operational-test' },
    info: { name: 'ULTRON-test' },
    hybrid: { local_only: true },
    approvals_pending: 2,
    providers: [
      {
        id: 'ollama',
        label: 'Ollama',
        configured: true,
        local: true,
        env_key: null,
        models: ['test-model'],
        stats: { calls: 1, successes: 1, failures: 0, avg_latency_ms: 12 },
      },
    ],
    devices: [],
    automation: { reminders: 3, tasks: 4 },
  })),
  getModes: vi.fn(async () => ({
    modes: [
      {
        id: 'local',
        label: 'Local only',
        description: 'Runs locally',
        local_only: true,
        cloud_only: false,
        agent: false,
        tier: 'standard',
      },
    ],
  })),
  planRouting: vi.fn(async () => ({
    mode: 'local',
    distribution: {},
    tier: 'standard',
    complexity_score: 0.1,
    candidates: [],
    rationale: [],
    private: true,
  })),
  getProviders: vi.fn(async () => ({
    providers: [
      {
        id: 'ollama',
        label: 'Ollama',
        configured: true,
        local: true,
        env_key: null,
        models: ['test-model'],
        stats: { calls: 1, successes: 1, failures: 0, avg_latency_ms: 12 },
      },
    ],
    local_only: true,
  })),
  getHybridStatus: vi.fn(async () => ({
    cloud_core: {},
    windows_node: {},
    selected: null,
    omniroute: { reachable: true },
    ollama: { reachable: false, models: [] },
    local_only: true,
  })),
  investigateOsint: vi.fn(async () => ({})),
  listInvestigations: vi.fn(async () => ({ investigations: [] })),
  getInvestigationReport: vi.fn(async () => ({ markdown: '' })),
  deepResearch: vi.fn(async () => ({
    query: '',
    report_markdown: '',
    sources: [],
    claims: [],
    contradictions: [],
  })),
  listPlugins: vi.fn(async () => ({ plugins: [] })),
  setPluginEnabled: vi.fn(async () => ({})),
  listMcpServers: vi.fn(async () => ({ servers: [] })),
  addMcpServer: vi.fn(async () => ({ message: 'ok' })),
  listVaultDocuments: vi.fn(async () => ({ documents: [] })),
  searchVault: vi.fn(async () => ({ results: [] })),
  addVaultDocument: vi.fn(async () => ({ id: 'doc-1' })),
  indexVaultPath: vi.fn(async () => ({ id: 'doc-2' })),
  summarizeVaultDocument: vi.fn(async () => ({ summary: '' })),
  listReminders: vi.fn(async () => ({ reminders: [] })),
  addReminder: vi.fn(async () => ({ id: 'r1', text: '', due_at: '' })),
  deleteReminder: vi.fn(async () => ({})),
  listTasks: vi.fn(async () => ({ tasks: [] })),
  createTask: vi.fn(async () => ({ id: 't1' })),
  morningBrief: vi.fn(async () => ({ brief: '' })),
  listMemories: vi.fn(async () => ({ memories: [] })),
  addMemory: vi.fn(async () => ({
    id: 'm1',
    text: '',
    scope: '',
    project: '',
    kind: '',
    created_at: '',
  })),
  deleteMemory: vi.fn(async () => ({})),
  searchMemories: vi.fn(async () => ({ results: [] })),
  getAuditLog: vi.fn(async () => ({ actions: [] })),
  listDevices: vi.fn(async () => ({ devices: [] })),
  registerDevice: vi.fn(async () => ({
    device: {
      id: 'd1',
      name: 'Test device',
      kind: 'phone',
      created_at: '',
      last_seen_at: null,
      revoked: false,
    },
    token: 'test-token',
  })),
  revokeDevice: vi.fn(async () => ({})),
}));

import CentresPage, { MissionControlOverview } from './CentresPage';
import { getModes, getOverview, getProviders } from '../lib/centres-api';

describe('CentresPage', () => {
  it('renders the ULTRON Mission Control shell with tab labels', () => {
    const html = renderToStaticMarkup(
      <MemoryRouter initialEntries={['/centres']}>
        <CentresPage />
      </MemoryRouter>,
    );

    expect(html).toContain('ULTRON');
    expect(html).toContain('Mission Control');
    expect(html).toContain('Providers');
    expect(html).toContain('Knowledge Vault');
    expect(html).toContain('Loading mission control overview');
  });

  it('renders the async overview health status', async () => {
    const overview = await getOverview();
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <MissionControlOverview overview={overview} />
      </MemoryRouter>,
    );

    expect(html).toContain('operational-test');
    expect(html).toContain('1 configured');
    expect(html).toContain('Approvals pending');
  });

  it('resolves mocked modes and providers', async () => {
    const modes = await getModes();
    expect(modes.modes[0]?.label).toBe('Local only');

    const providers = await getProviders();
    expect(providers.providers[0]?.label).toBe('Ollama');
    expect(providers.local_only).toBe(true);
  });
});
