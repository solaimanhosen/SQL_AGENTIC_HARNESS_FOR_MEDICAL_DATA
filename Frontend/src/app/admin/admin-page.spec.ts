import { signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Router } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';

import { AgentApi, ApiError } from '../api/agent-api';
import {
  AdminDataset,
  AdminMetrics,
  AdminOverview,
  AdminSettings,
  AdminUsage,
  AdminUsagePerson,
  AdminUser,
  JobInfo,
  RunRecord,
} from '../api/admin-types';
import { AuthUser, UsageLimit } from '../api/types';
import { provideAppRouter } from '../app.config';
import { catalogFixture, userFixture } from '../testing/fixtures';
import { AdminApi, RunEvent } from './admin-api';
import { duration, millis } from './format';
import { monitoringCharts } from './monitoring-section';

const ADMIN = userFixture({
  id: 'a'.repeat(32),
  email: 'admin@example.org',
  name: 'Ada Admin',
  role: 'admin',
});

function run(overrides: Partial<RunRecord> = {}): RunRecord {
  return {
    id: '0123456789abcdef',
    job: 'tests',
    status: 'passed',
    started_by: ADMIN.id,
    started_at: '2026-10-22T01:00:00Z',
    finished_at: '2026-10-22T01:00:20Z',
    exit_code: 0,
    choices: {},
    summary: { verdict: '519 passed, 0 failed, 3 skipped', seconds: 19.8 },
    ...overrides,
  };
}

function job(id: string, overrides: Partial<JobInfo> = {}): JobInfo {
  return {
    id,
    label:
      id === 'tests'
        ? 'Unit tests'
        : id === 'connections'
          ? 'Setup and connections'
          : 'Evaluation, live',
    description: `The ${id} job.`,
    cost: id === 'tests' ? 'Free' : 'A fraction of a cent',
    paid: id !== 'tests',
    enabled: true,
    disabled_reason: null,
    timeout_seconds: 600,
    choices: [],
    running: false,
    latest: null,
    ...overrides,
  };
}

const OVERVIEW: AdminOverview = {
  service: { started_at: '2026-10-22T00:00:00Z', uptime_seconds: 3725 },
  database: { ok: true, tables: 18, as_of: '2026-08-16' },
  dataset: { id: 'synthea', label: 'Synthea patient records' },
  application_database: { schema_version: 5 },
  anthropic_key_set: true,
  default_model: 'claude-opus-5',
  default_effort: 'high',
  google_enabled: false,
  email_enabled: false,
  registration_open: true,
  people: { accounts: 3, admins: 1, disabled: 1 },
  conversations: { conversations: 12, questions: 4 },
  budget: {
    day: '2026-10-22',
    running: 1,
    max_concurrent_runs: 4,
    spent_today: 1_000_000,
    reserved_today: 60_000,
    daily_token_budget: 5_000_000,
  },
  latest_checks: {
    tests: run(),
    security: run({
      id: 'fedcba9876543210',
      job: 'security',
      status: 'failed',
      summary: { verdict: '77 of 78 behaved as expected.' },
    }),
  },
};

const METRICS: AdminMetrics = {
  days: 2,
  requests: {
    days: [
      { day: '2026-10-21', requests: 10, errors: 0, refused: 1, p50_ms: 20, p95_ms: 200 },
      { day: '2026-10-22', requests: 5, errors: 1, refused: 0, p50_ms: 30, p95_ms: 2400 },
    ],
    total: 15,
    errors: 1,
    refused: 1,
    p50_ms: 25,
    p95_ms: 2400,
    refusals: { unauthenticated: 1 },
  },
  runs: {
    days: [
      {
        day: '2026-10-21',
        questions: 2,
        input_tokens: 30_000,
        output_tokens: 600,
        estimated_cost_usd: 0.17,
      },
      { day: '2026-10-22', questions: 0, input_tokens: 0, output_tokens: 0, estimated_cost_usd: 0 },
    ],
    by_model: [
      {
        model: 'claude-opus-5',
        label: 'Opus 5',
        questions: 2,
        input_tokens: 30_000,
        output_tokens: 600,
        estimated_cost_usd: 0.17,
      },
    ],
    by_user: [
      {
        user_id: ADMIN.id,
        email: 'admin@example.org',
        questions: 2,
        input_tokens: 30_000,
        output_tokens: 600,
        estimated_cost_usd: 0.17,
      },
    ],
    questions: 2,
    estimated_cost_usd: 0.17,
  },
  logs: { requests: true, runs: true },
};

const PEOPLE: AdminUser[] = [
  {
    id: ADMIN.id,
    email: ADMIN.email,
    name: ADMIN.name,
    role: 'admin',
    disabled: false,
    has_password: true,
    google_linked: false,
    created_at: '2026-10-01T00:00:00Z',
    last_seen_at: '2026-10-22T01:00:00Z',
    conversations: 12,
    questions_this_month: 40,
  },
  {
    id: 'b'.repeat(32),
    email: 'bo@example.org',
    name: '',
    role: 'user',
    disabled: false,
    has_password: true,
    google_linked: true,
    created_at: '2026-10-05T00:00:00Z',
    last_seen_at: null,
    conversations: 0,
    questions_this_month: 0,
  },
];

const FALLBACK_LIMIT: UsageLimit = { unit: 'tokens', amount: 1_000_000, period: 'day' };

/** One person's standing, by default following the default limit with a quarter of it used. */
function standing(overrides: Partial<AdminUsagePerson>): AdminUsagePerson {
  return {
    id: 'b'.repeat(32),
    email: 'bo@example.org',
    name: '',
    role: 'user',
    disabled: false,
    limit: FALLBACK_LIMIT,
    personal_limit: false,
    period_start: '2026-10-22T00:00:00+00:00',
    resets_at: '2026-10-23T00:00:00+00:00',
    used_tokens: 250_000,
    used_cost_usd: 1.25,
    held_tokens: 0,
    held_cost_usd: 0,
    used: 250_000,
    remaining: 750_000,
    month_questions: 9,
    month_tokens: 300_000,
    month_cost_usd: 1.5,
    ...overrides,
  };
}

const USAGE: Omit<AdminUsage, 'default' | 'people'> = {
  month_start: '2026-10-01',
  month_questions: 49,
  month_tokens: 1_300_000,
  month_cost_usd: 6.5042,
};

const USAGE_PEOPLE: AdminUsagePerson[] = [
  standing({
    id: ADMIN.id,
    email: ADMIN.email,
    name: ADMIN.name,
    role: 'admin',
    limit: { unit: 'usd', amount: 5, period: 'month' },
    personal_limit: true,
    resets_at: '2026-11-01T00:00:00+00:00',
    used_cost_usd: 5.0042,
    used: 5.0042,
    remaining: 0,
    month_questions: 40,
    month_tokens: 1_000_000,
    month_cost_usd: 5.0042,
  }),
  standing({}),
];

function datasetFixture(overrides: Partial<AdminDataset> = {}): AdminDataset {
  return {
    id: 'synthea',
    label: 'Synthea patient records',
    description: 'Synthetic clinical records for 108 patients.',
    active: true,
    available: true,
    tables: 18,
    as_of: '2026-08-16',
    problem: null,
    conversations: 5,
    ...overrides,
  };
}

const UM_DATASET = datasetFixture({
  id: 'um',
  label: 'Utilization management, Q1 2024',
  description: 'Synthetic utilization reviews.',
  active: false,
  tables: 9,
  as_of: '2024-03-31',
  conversations: 2,
});

function fakes(user: AuthUser = ADMIN) {
  const api = {
    signedOut: signal(0),
    me: vi.fn(async () => user),
    authConfig: vi.fn(async () => ({ registration_open: true, google_enabled: false })),
    logout: vi.fn(async () => undefined),
    models: vi.fn(async () => catalogFixture()),
    conversations: vi.fn(async () => []),
    health: vi.fn(async () => ({
      status: 'ok',
      database: true,
      tables: 18,
      model: 'm',
      as_of: '2026-08-16',
    })),
  };
  let jobs = [job('tests', { latest: run() }), job('connections')];
  let datasets = [datasetFixture(), UM_DATASET];
  let settings: AdminSettings = {
    registration_open: true,
    usage_limit_default: null,
    usage_limit_in_force: FALLBACK_LIMIT,
  };
  let people = USAGE_PEOPLE;
  const admin = {
    overview: vi.fn(async () => OVERVIEW),
    metrics: vi.fn(async (_days: number) => METRICS),
    jobs: vi.fn(async () => jobs),
    runs: vi.fn(async () => [run()]),
    run: vi.fn(async (_id: string) => run({ output: 'line one\n<b>not bold</b>' })),
    startRun: vi.fn(async (id: string, _choices: Record<string, string>) => {
      jobs = jobs.map((item) => (item.id === id ? { ...item, running: true } : item));
      return run({
        id: '1111111111111111',
        job: id,
        status: 'running',
        finished_at: null,
        summary: {},
      });
    }),
    cancelRun: vi.fn(async () => ({ cancelling: true })),
    follow: vi.fn(async function* (_id: string): AsyncGenerator<RunEvent> {
      yield { type: 'line', text: 'collected 519 items' };
      yield { type: 'line', text: '<img src=x onerror=alert(1)>' };
      jobs = jobs.map((item) => ({ ...item, running: false }));
      yield {
        type: 'done',
        run: run({
          id: '1111111111111111',
          status: 'failed',
          summary: {
            verdict: '518 passed, 1 failed, 0 skipped',
            failed: ['tests.test_x::test_y'],
            seconds: 21,
          },
        }),
      };
    }),
    users: vi.fn(async () => PEOPLE),
    changeUser: vi.fn(async (id: string, changes: { limit?: UsageLimit | null }) => {
      if ('limit' in changes) {
        // As the service does: their own limit, or the default again.
        people = people.map((person) =>
          person.id === id
            ? {
                ...person,
                limit: changes.limit ?? settings.usage_limit_in_force,
                personal_limit: changes.limit !== null,
              }
            : person,
        );
      }
      return { id, ...changes };
    }),
    resetPassword: vi.fn(async () => ({ temporary_password: 'Tmp-Pass-123456' })),
    settings: vi.fn(async () => settings),
    changeSettings: vi.fn(async (changes: Partial<AdminSettings>) => {
      settings = { ...settings, ...changes };
      settings.usage_limit_in_force = settings.usage_limit_default ?? FALLBACK_LIMIT;
      return settings;
    }),
    usage: vi.fn(async (): Promise<AdminUsage> => ({ ...USAGE, default: settings, people })),
    datasets: vi.fn(async () => datasets),
    activateDataset: vi.fn(async (id: string) => {
      datasets = datasets.map((item) => ({ ...item, active: item.id === id }));
      return datasets.find((item) => item.id === id)!;
    }),
  };
  return { api, admin };
}

async function open(url: string, user: AuthUser = ADMIN) {
  const { api, admin } = fakes(user);
  TestBed.configureTestingModule({
    providers: [
      { provide: AgentApi, useValue: api },
      { provide: AdminApi, useValue: admin },
      provideAppRouter(),
    ],
  });
  const harness = await RouterTestingHarness.create();
  await harness.navigateByUrl(url);
  await settle(harness);
  return { harness, page: harness.routeNativeElement as HTMLElement, admin };
}

async function settle(harness: RouterTestingHarness) {
  for (let i = 0; i < 4; i++) {
    await harness.fixture.whenStable();
  }
}

/** Press the confirm button of the dialog that is open. */
async function confirmDialog(harness: RouterTestingHarness) {
  await settle(harness);
  (document.querySelector('app-confirm-dialog .confirm') as HTMLButtonElement).click();
  await settle(harness);
}

const address = () => TestBed.inject(Router).url;
const texts = (root: ParentNode, selector: string) =>
  [...root.querySelectorAll(selector)].map((item) => item.textContent?.trim());

describe('reaching the admin console', () => {
  it('is for admins only', async () => {
    await open('/admin', userFixture());
    expect(address()).toBe('/');
  });

  it('shows the admin item in the avatar menu only to admins', async () => {
    const { harness, page } = await open('/admin');
    (page.querySelector('app-profile-menu button') as HTMLButtonElement).click();
    await settle(harness);
    expect(texts(document, '.profile .menu-item')).toEqual([
      'Account settings',
      'Admin console',
      'Sign out',
    ]);
  });

  it('opens on the overview, with its sections in the address', async () => {
    const { harness, page } = await open('/admin');
    expect(texts(page, '.tab')).toEqual([
      'Overview',
      'Checks',
      'Monitoring',
      'People',
      'Usage',
      'Datasets',
      'Settings',
    ]);
    await harness.navigateByUrl('/admin?tab=people');
    await settle(harness);
    expect(page.querySelector('.tab[aria-current=page]')?.textContent?.trim()).toBe('People');
  });
});

describe('the overview', () => {
  it('shows the state of each part, the budget and the latest checks', async () => {
    const { page } = await open('/admin');
    const tiles = texts(page, '.tile .name');
    expect(tiles).toEqual([
      'Dataset',
      'Anthropic API key',
      'Sign-in',
      'Service',
      'People',
      'Conversations',
    ]);
    expect(page.querySelector('.tile .big')?.textContent?.trim()).toBe('1h 2m');
    expect(page.querySelector('[role=meter]')?.getAttribute('aria-valuenow')).toBe('1060000');
    expect(texts(page, '.tile .detail')[0]).toBe(
      'Synthea patient records · 18 tables · data as of 2026-08-16',
    );
    expect(texts(page, '.checks .check-name')).toContain('Security catalogue');
    expect(page.querySelector('.checks .state.bad')?.textContent?.trim()).toBe('Failed');
  });
});

describe('checks', () => {
  it('runs a free check and shows its output as text, then its verdict and failures', async () => {
    const { harness, page, admin } = await open('/admin?tab=checks');
    const run = page.querySelector('.job .run') as HTMLButtonElement;
    run.click();
    await settle(harness);
    expect(admin.startRun).toHaveBeenCalledWith('tests', {});
    expect(page.querySelector('.log')?.textContent).toBe(
      'collected 519 items\n<img src=x onerror=alert(1)>',
    );
    expect(page.querySelector('.log img')).toBeNull();
    expect(page.querySelector('.verdict')?.textContent?.trim()).toBe(
      '518 passed, 1 failed, 0 skipped',
    );
    expect(texts(page, '.failed li')).toEqual(['tests.test_x::test_y']);
  });

  it('asks before a check that costs money, and starts nothing if cancelled', async () => {
    const { harness, page, admin } = await open('/admin?tab=checks');
    const paid = page.querySelectorAll<HTMLButtonElement>('.job .run')[1];
    paid.click();
    await settle(harness);
    expect(document.querySelector('app-confirm-dialog p')?.textContent).toContain(
      'costs money: A fraction of a cent',
    );
    (document.querySelector('app-confirm-dialog .secondary') as HTMLButtonElement).click();
    await settle(harness);
    expect(admin.startRun).not.toHaveBeenCalled();

    paid.click();
    await confirmDialog(harness);
    expect(admin.startRun).toHaveBeenCalledWith('connections', {});
  });

  it("shows a past run's kept output from the history", async () => {
    const { harness, page } = await open('/admin?tab=checks');
    expect(texts(page, 'tbody td:nth-child(5)')).toEqual(['You']);
    (page.querySelector('tbody .tool') as HTMLButtonElement).click();
    await settle(harness);
    expect(page.querySelector('.log')?.textContent).toBe('line one\n<b>not bold</b>');
    expect(page.querySelector('.log b')).toBeNull();
  });
});

describe('monitoring', () => {
  it('draws four daily charts from the logs, citing no query, and switches the period', async () => {
    const { harness, page, admin } = await open('/admin?tab=monitoring');
    expect(texts(page, 'app-chart-view .title')).toEqual([
      'Requests per day',
      'Response time per day (ms)',
      'Questions answered per day',
      'Estimated model cost per day (USD)',
    ]);
    expect(page.querySelector('app-chart-view .cite')).toBeNull();
    expect(texts(page, '.figure')).toEqual(['15', '1', '1', '2.4 s', '2', '$0.17']);
    const period = page.querySelector('#period') as HTMLSelectElement;
    period.value = '30';
    period.dispatchEvent(new Event('change'));
    await settle(harness);
    expect(admin.metrics).toHaveBeenLastCalledWith(30);
  });

  it('builds each chart from the right figures', () => {
    const [requests, times, questions] = monitoringCharts(METRICS);
    expect(requests.x).toEqual(['10-21', '10-22']);
    expect(requests.series.map((series) => series.values)).toEqual([
      [10, 5],
      [1, 0],
      [0, 1],
    ]);
    expect(times.series[1].values).toEqual([200, 2400]);
    expect(questions.series[0].values).toEqual([2, 0]);
  });
});

describe('people', () => {
  it('lists accounts, finds one, and keeps your own row out of reach', async () => {
    const { harness, page } = await open('/admin?tab=people');
    expect(texts(page, 'tbody .name')).toEqual(['Ada Admin', 'bo@example.org']);
    (page.querySelector('tbody tr:first-child button') as HTMLButtonElement).click();
    await settle(harness);
    expect(document.querySelector('.menu .menu-label')?.textContent).toContain('This is you');
    expect(texts(document, '.menu .menu-item')).toEqual(['Set a temporary password']);

    const search = page.querySelector('#people-search') as HTMLInputElement;
    search.value = 'BO@';
    search.dispatchEvent(new Event('input'));
    await settle(harness);
    expect(texts(page, 'tbody .name')).toEqual(['bo@example.org']);
  });

  it('makes someone an admin after asking', async () => {
    const { harness, page, admin } = await open('/admin?tab=people');
    (page.querySelector('tbody tr:nth-child(2) button') as HTMLButtonElement).click();
    await settle(harness);
    [...document.querySelectorAll<HTMLButtonElement>('.menu .menu-item')]
      .find((item) => item.textContent?.trim() === 'Make an admin')!
      .click();
    await confirmDialog(harness);
    expect(admin.changeUser).toHaveBeenCalledWith('b'.repeat(32), { role: 'admin' });
  });

  it('shows a temporary password once', async () => {
    const { harness, page, admin } = await open('/admin?tab=people');
    (page.querySelector('tbody tr:nth-child(2) button') as HTMLButtonElement).click();
    await settle(harness);
    [...document.querySelectorAll<HTMLButtonElement>('.menu .menu-item')]
      .find((item) => item.textContent?.trim() === 'Set a temporary password')!
      .click();
    await confirmDialog(harness);
    expect(admin.resetPassword).toHaveBeenCalledWith('b'.repeat(32));
    expect(page.querySelector('.secret')?.textContent).toBe('Tmp-Pass-123456');
    [...page.querySelectorAll<HTMLButtonElement>('.reveal button')]
      .find((item) => item.textContent?.trim() === 'Done')!
      .click();
    await settle(harness);
    expect(page.querySelector('.secret')).toBeNull();
  });
});

describe('datasets', () => {
  it('shows each dataset, which is active, and what each keeps', async () => {
    const { page } = await open('/admin?tab=datasets');
    expect(texts(page, '.dataset h3')).toEqual(['Synthea patient records', UM_DATASET.label]);
    expect(page.querySelector('.dataset.current h3')?.textContent?.trim()).toBe(
      'Synthea patient records',
    );
    expect(page.querySelector('.dataset.current .state')?.textContent?.trim()).toBe('Active');
    expect(page.querySelector('.dataset.current .switch')).toBeNull();
    expect(texts(page, '.dataset:not(.current) dd')).toEqual(['9', '2024-03-31', '2']);
  });

  it('switches only after asking, saying that nothing is deleted', async () => {
    const { harness, page, admin } = await open('/admin?tab=datasets');
    (page.querySelector('.dataset:not(.current) .switch') as HTMLButtonElement).click();
    await settle(harness);
    const message = document.querySelector('app-confirm-dialog p')?.textContent ?? '';
    expect(message).toContain('answered from Utilization management, Q1 2024');
    expect(message).toContain('The 5 conversations on Synthea patient records are kept');
    (document.querySelector('app-confirm-dialog .secondary') as HTMLButtonElement).click();
    await settle(harness);
    expect(admin.activateDataset).not.toHaveBeenCalled();

    (page.querySelector('.dataset:not(.current) .switch') as HTMLButtonElement).click();
    await confirmDialog(harness);
    expect(admin.activateDataset).toHaveBeenCalledWith('um');
    expect(page.querySelector('.settings-status')?.textContent?.trim()).toBe(
      'Questions are now answered from Utilization management, Q1 2024.',
    );
    expect(page.querySelector('.dataset.current h3')?.textContent?.trim()).toBe(UM_DATASET.label);
  });

  it('cannot switch to a dataset that is not built, and says how to build it', async () => {
    const { harness, page, admin } = await open('/admin?tab=datasets');
    admin.datasets.mockResolvedValue([
      datasetFixture(),
      {
        ...UM_DATASET,
        available: false,
        tables: 0,
        as_of: null,
        problem:
          'Its database has not been built. In Backend, run: python -m sql_agent.load_data --dataset um',
      },
    ]);
    await harness.navigateByUrl('/admin?tab=overview');
    await harness.navigateByUrl('/admin?tab=datasets');
    await settle(harness);
    const button = page.querySelector('.dataset:not(.current) .switch') as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(page.querySelector('.dataset:not(.current) .state')?.textContent?.trim()).toBe(
      'Unavailable',
    );
    expect(page.querySelector('.problem')?.textContent).toContain('load_data --dataset um');
  });

  it('shows the reason when the service refuses the switch', async () => {
    const { harness, page, admin } = await open('/admin?tab=datasets');
    admin.activateDataset.mockRejectedValue(
      new ApiError(409, 'questions_running', '1 question is being answered.'),
    );
    (page.querySelector('.dataset:not(.current) .switch') as HTMLButtonElement).click();
    await confirmDialog(harness);
    const status = page.querySelector('.settings-status');
    expect(status?.textContent?.trim()).toBe('1 question is being answered.');
    expect(status?.classList).toContain('error');
  });

  it('starts a dataset check on the dataset in use', async () => {
    const { harness, page, admin } = await open('/admin?tab=checks');
    const choice = {
      name: 'dataset',
      label: 'Dataset',
      options: ['synthea', 'um'],
      default: 'synthea',
    };
    admin.jobs.mockResolvedValue([
      job('tests', { id: 'semantics', paid: false, choices: [choice] }),
    ]);
    admin.overview.mockResolvedValue({
      ...OVERVIEW,
      dataset: { id: 'um', label: UM_DATASET.label },
    });
    await harness.navigateByUrl('/admin?tab=overview');
    await harness.navigateByUrl('/admin?tab=checks');
    await settle(harness);
    expect((page.querySelector('.choice select') as HTMLSelectElement).value).toBe('um');
    (page.querySelector('.job .run') as HTMLButtonElement).click();
    await settle(harness);
    expect(admin.startRun).toHaveBeenCalledWith('semantics', { dataset: 'um' });
  });
});

/** Type into the limit dialog that is open, as a person would. */
async function fillLimit(
  harness: RouterTestingHarness,
  { amount, unit, period }: { amount?: string; unit?: string; period?: string },
) {
  await settle(harness);
  const set = (selector: string, value: string, event: string) => {
    const field = document.querySelector('app-limit-dialog ' + selector) as HTMLInputElement;
    field.value = value;
    field.dispatchEvent(new Event(event));
  };
  if (unit !== undefined) {
    set('#limit-unit', unit, 'change');
  }
  if (period !== undefined) {
    set('#limit-period', period, 'change');
  }
  if (amount !== undefined) {
    set('#limit-amount', amount, 'input');
  }
  await settle(harness);
}

const dialogButton = (label: string) =>
  [...document.querySelectorAll<HTMLButtonElement>('app-limit-dialog button')].find(
    (button) => button.textContent?.trim() === label,
  );

describe('usage', () => {
  it('lists everyone against their limit, with the month for all', async () => {
    const { harness, page } = await open('/admin?tab=usage');
    expect(page.querySelector('.tab[aria-current=page]')?.textContent?.trim()).toBe('Usage');
    expect(page.querySelector('.in-force')?.textContent).toBe('1,000,000 tokens per day');
    expect(page.querySelector('.source')?.textContent).toContain(
      'SQL_AGENT_USER_DAILY_TOKEN_BUDGET',
    );
    expect(
      page.querySelector('#usage-title + .settings-lead')?.textContent?.replace(/\s+/g, ' ').trim(),
    ).toBe('October 2026: 49 questions · 1,300,000 tokens · about $6.50 across everyone.');

    expect(texts(page, 'tbody .name')).toEqual(['Ada Admin', 'bo@example.org']);
    const [mine, theirs] = [...page.querySelectorAll('tbody tr')];
    expect(texts(mine, '.amount')).toEqual(['$5.00 per month', '$5.00', '$5.00']);
    expect(mine.querySelector('.state')?.textContent).toBe('Own');
    expect(mine.querySelector('[role=meter]')?.classList.contains('full')).toBe(true);
    expect(texts(mine, '.month .detail')).toEqual(['40 questions', '1,000,000 tokens']);
    expect(mine.querySelector('.resets')?.textContent?.trim()).toBe(
      'Resets 1 November 2026 at 00:00 UTC',
    );
    expect(texts(theirs, '.amount')).toEqual([
      '1,000,000 tokens per day',
      '250,000 tokens',
      '$1.50',
    ]);
    expect(theirs.querySelector('.state')?.textContent).toBe('Default');
    const meter = theirs.querySelector('[role=meter]')!;
    expect(meter.getAttribute('aria-label')).toBe('Limit used by bo@example.org');
    expect((meter.querySelector('span') as HTMLElement).style.width).toBe('25%');

    const search = page.querySelector('#usage-search') as HTMLInputElement;
    search.value = 'ADA';
    search.dispatchEvent(new Event('input'));
    await settle(harness);
    expect(texts(page, 'tbody .name')).toEqual(['Ada Admin']);
  });

  it('sets the default limit for everyone, and can go back to the budget in .env', async () => {
    const { harness, page, admin } = await open('/admin?tab=usage');
    (page.querySelector('.default button') as HTMLButtonElement).click();
    await settle(harness);
    // The form starts from what is in force, and there is nothing to remove yet.
    expect((document.querySelector('#limit-amount') as HTMLInputElement).value).toBe('1000000');
    expect(dialogButton('Use the budget from .env')).toBeUndefined();
    await fillLimit(harness, { unit: 'usd', period: 'month', amount: '5' });
    expect(document.querySelector('#limit-preview')?.textContent?.trim()).toBe('$5.00 per month');
    dialogButton('Save')!.click();
    await settle(harness);

    expect(admin.changeSettings).toHaveBeenCalledWith({
      usage_limit_default: { unit: 'usd', amount: 5, period: 'month' },
    });
    expect(page.querySelector('.in-force')?.textContent).toBe('$5.00 per month');
    expect(page.querySelector('.source')?.textContent?.trim()).toBe('Set here by an admin.');
    expect(document.querySelector('app-limit-dialog')).toBeNull();

    (page.querySelector('.default button') as HTMLButtonElement).click();
    await settle(harness);
    dialogButton('Use the budget from .env')!.click();
    await settle(harness);
    expect(admin.changeSettings).toHaveBeenLastCalledWith({ usage_limit_default: null });
    expect(page.querySelector('.in-force')?.textContent).toBe('1,000,000 tokens per day');
  });

  it('gives a person their own limit, and takes it back', async () => {
    const { harness, page, admin } = await open('/admin?tab=usage');
    const button = () =>
      page.querySelector('tbody tr:nth-child(2) .limit button') as HTMLButtonElement;
    expect(button().getAttribute('aria-label')).toBe('Set the limit for bo@example.org');
    button().click();
    await settle(harness);
    expect(document.querySelector('#limit-dialog-title')?.textContent).toBe(
      'Limit for bo@example.org',
    );
    expect(dialogButton('Follow the default')).toBeUndefined();
    await fillLimit(harness, { unit: 'tokens', period: 'week', amount: '250000' });
    dialogButton('Save')!.click();
    await settle(harness);
    const limit = { unit: 'tokens', amount: 250_000, period: 'week' };
    expect(admin.changeUser).toHaveBeenCalledWith('b'.repeat(32), { limit });
    expect(admin.usage).toHaveBeenCalledTimes(2);
    expect(page.querySelector('tbody tr:nth-child(2) .state')?.textContent).toBe('Own');

    button().click();
    await settle(harness);
    dialogButton('Follow the default')!.click();
    await settle(harness);
    expect(admin.changeUser).toHaveBeenLastCalledWith('b'.repeat(32), { limit: null });
    expect(page.querySelector('tbody tr:nth-child(2) .state')?.textContent).toBe('Default');
  });

  it('will not save an amount the service would refuse, and changes nothing on Cancel', async () => {
    const { harness, page, admin } = await open('/admin?tab=usage');
    (page.querySelector('.default button') as HTMLButtonElement).click();
    await fillLimit(harness, { unit: 'tokens', amount: '500' });
    expect(document.querySelector('#limit-preview')?.textContent?.trim()).toBe(
      'A limit in tokens is between 1,000 and 10,000,000,000.',
    );
    expect(dialogButton('Save')!.disabled).toBe(true);
    await fillLimit(harness, { amount: '' });
    expect(document.querySelector('#limit-preview')?.textContent?.trim()).toBe('Enter an amount.');
    await fillLimit(harness, { unit: 'usd', amount: '0.005' });
    expect(dialogButton('Save')!.disabled).toBe(true);

    dialogButton('Cancel')!.click();
    await settle(harness);
    expect(document.querySelector('app-limit-dialog')).toBeNull();
    expect(admin.changeSettings).not.toHaveBeenCalled();
  });

  it('shows the reason when the service refuses a limit', async () => {
    const { harness, page, admin } = await open('/admin?tab=usage');
    admin.changeUser.mockRejectedValueOnce(new ApiError(404, 'unknown_user', 'No such account.'));
    (page.querySelector('tbody tr:nth-child(2) .limit button') as HTMLButtonElement).click();
    await fillLimit(harness, { amount: '2000000' });
    dialogButton('Save')!.click();
    await settle(harness);
    expect(page.querySelector('.settings-status.error')?.textContent).toBe('No such account.');
  });
});

describe('settings', () => {
  it('closes registration', async () => {
    const { harness, page, admin } = await open('/admin?tab=settings');
    const toggle = page.querySelector('.toggle-switch input') as HTMLInputElement;
    expect(toggle.checked).toBe(true);
    toggle.click();
    await settle(harness);
    expect(admin.changeSettings).toHaveBeenCalledWith({ registration_open: false });
    expect(page.querySelector('.toggle-switch + .settings-status')?.textContent?.trim()).toBe(
      'Registration is closed.',
    );
  });
});

describe('formatting', () => {
  it('reads durations and times the way people say them', () => {
    expect(duration(12.4)).toBe('12s');
    expect(duration(245)).toBe('4m 05s');
    expect(duration(3725)).toBe('1h 2m');
    expect(duration(null)).toBe('–');
    expect(millis(180)).toBe('180 ms');
    expect(millis(2400)).toBe('2.4 s');
  });
});
