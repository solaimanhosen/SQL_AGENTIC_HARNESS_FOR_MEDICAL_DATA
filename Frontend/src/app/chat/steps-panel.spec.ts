import { TestBed } from '@angular/core/testing';

import { Step } from '../api/types';
import { StepsPanel } from './steps-panel';
import { describeResult, describeStep, mergeStep, queriesRun } from './steps';

const PLAN: Step = {
  id: 1,
  kind: 'reasoning',
  detail: 'Count the patients, then check the codes.',
  status: 'ok',
};
const TURN: Step = {
  id: 2,
  kind: 'turn',
  detail: 'Asked for 2 queries',
  status: 'ok',
  input_tokens: 9150,
  output_tokens: 40,
};
const FAILED: Step = {
  id: 3,
  kind: 'sql',
  detail: 'SELECT ssn FROM patients',
  status: 'error',
  tool: 'run_sql',
  input: { query: 'SELECT ssn FROM patients' },
  sql: 'SELECT ssn FROM patients',
  error: 'BlockedColumnError: access to patients.ssn is prohibited',
};
const RAN: Step = {
  id: 4,
  kind: 'sql',
  detail: 'SELECT gender, COUNT(*) AS n FROM patients GROUP BY gender',
  status: 'ok',
  tool: 'run_sql',
  input: { query: 'SELECT gender, COUNT(*) AS n FROM patients GROUP BY gender' },
  sql: 'SELECT gender, COUNT(*) AS n FROM patients GROUP BY gender',
  query_number: 1,
  row_count: 2,
  elapsed_ms: 3.4,
  columns: ['gender', 'n'],
  preview: [
    ['F', 51],
    ['M', 57],
  ],
  retry: 1,
};
const LATER: Step = { id: 5, kind: 'reasoning', detail: 'Both figures agree.', status: 'ok' };

async function render(steps: Step[], working = false) {
  const fixture = TestBed.createComponent(StepsPanel);
  fixture.componentRef.setInput('steps', steps);
  fixture.componentRef.setInput('working', working);
  await fixture.whenStable();
  const element = fixture.nativeElement as HTMLElement;
  return {
    fixture,
    element,
    details: () => element.querySelector('details') as HTMLDetailsElement,
  };
}

function text(element: Element | null | undefined): string {
  return (element?.textContent ?? '').replace(/\s+/g, ' ').trim();
}

/** Open or close the panel as a person does, by its heading. */
async function press(details: HTMLDetailsElement, fixture: { whenStable(): Promise<unknown> }) {
  (details.querySelector('summary') as HTMLElement).click();
  await fixture.whenStable();
}

describe('StepsPanel', () => {
  it('shows nothing until there is a step', async () => {
    const { element } = await render([], true);
    expect(element.querySelector('details')).toBeNull();
  });

  it('is open while the agent works and closes when the answer arrives', async () => {
    const { fixture, details } = await render([PLAN], true);
    expect(details().open).toBe(true);

    fixture.componentRef.setInput('working', false);
    await fixture.whenStable();
    expect(details().open).toBe(false);
  });

  it('is closed for an answer that is already there, such as a reopened chat', async () => {
    const { details } = await render([PLAN, TURN, RAN]);
    expect(details().open).toBe(false);
    expect(text(details().querySelector('summary .title'))).toBe('Steps');
    expect(text(details().querySelector('summary .count'))).toBe('3');
  });

  it('leaves the panel as the person set it', async () => {
    const closed = await render([PLAN], true);
    await press(closed.details(), closed.fixture);
    expect(closed.details().open).toBe(false);
    closed.fixture.componentRef.setInput('steps', [PLAN, TURN]);
    await closed.fixture.whenStable();
    expect(closed.details().open).toBe(false);

    TestBed.resetTestingModule();
    const opened = await render([PLAN, TURN, RAN]);
    await press(opened.details(), opened.fixture);
    expect(opened.details().open).toBe(true);
    opened.fixture.componentRef.setInput('working', true);
    await opened.fixture.whenStable();
    opened.fixture.componentRef.setInput('working', false);
    await opened.fixture.whenStable();
    expect(opened.details().open).toBe(true);
  });

  it('is not moved by the browser reporting that it opened or closed', async () => {
    const { fixture, details } = await render([PLAN], true);
    details().dispatchEvent(new Event('toggle'));
    fixture.componentRef.setInput('working', false);
    await fixture.whenStable();
    details().dispatchEvent(new Event('toggle'));
    await fixture.whenStable();
    expect(details().open).toBe(false);
  });

  it('lays out the plan, each model call and each tool call in order', async () => {
    const { element } = await render([PLAN, TURN, FAILED, RAN, LATER]);
    const rows = [...element.querySelectorAll('.step')];
    expect(rows.map((row) => text(row.querySelector('.what')))).toEqual([
      'Plan',
      'Asked for 2 queries',
      'A query failed, so the agent is correcting it',
      'Ran query 1',
      'Reasoning',
    ]);
    expect(text(rows[0].querySelector('.words'))).toBe('Count the patients, then check the codes.');
    expect(text(rows[1].querySelector('.tokens'))).toBe('9,150 input and 40 output tokens');
    expect(text(rows[4].querySelector('.words'))).toBe('Both figures agree.');
    expect(text(element.querySelector('.about'))).toContain('are not checked');
  });

  it('shows a query with its whole SQL, its row count and its first rows', async () => {
    const { element } = await render([RAN]);
    const row = element.querySelector('.step') as HTMLElement;
    expect(row.querySelector('pre')?.textContent).toBe(RAN.sql);
    expect(text(row.querySelector('.result'))).toBe('2 rows in 3 ms');
    expect([...row.querySelectorAll('th')].map(text)).toEqual(['gender', 'n']);
    expect(
      [...row.querySelectorAll('tbody tr')].map((line) =>
        [...line.querySelectorAll('td')].map(text),
      ),
    ).toEqual([
      ['F', '51'],
      ['M', '57'],
    ]);
    expect(row.querySelector('.more')).toBeNull();
    expect(element.querySelector('.about')).toBeNull();
  });

  it('says when a preview is only the start of the result', async () => {
    const { element } = await render([{ ...RAN, row_count: 40, truncated: true }]);
    expect(text(element.querySelector('.result'))).toBe(
      '40 rows in 3 ms. More matched than were returned',
    );
    expect(text(element.querySelector('.more'))).toContain('The first 2 of 40 rows');
  });

  it('shows an error and marks the attempt that follows as a retry', async () => {
    const { element } = await render([FAILED, RAN]);
    const [failed, retried] = [...element.querySelectorAll('.step')];
    expect(failed.classList.contains('bad')).toBe(true);
    expect(text(failed.querySelector('.error'))).toBe(FAILED.error);
    expect(failed.querySelector('pre')?.textContent).toBe('SELECT ssn FROM patients');
    expect(failed.querySelector('app-result-table')).toBeNull();
    expect(failed.querySelector('.retry')).toBeNull();
    expect(text(retried.querySelector('.retry'))).toBe('Retry 1');
  });

  it('marks a step that has not finished', async () => {
    const { element } = await render(
      [{ ...RAN, status: 'running', preview: undefined, row_count: undefined }],
      true,
    );
    const row = element.querySelector('.step') as HTMLElement;
    expect(text(row.querySelector('.what'))).toBe('Running a query');
    expect(text(row.querySelector('.running'))).toBe('Running');
    expect(row.querySelector('.result')).toBeNull();
  });

  it('shows what an analysis was asked to compute', async () => {
    const { element } = await render([
      {
        id: 1,
        kind: 'analysis',
        detail: 'trend by month over 71 rows',
        status: 'ok',
        tool: 'trend',
        input: {
          sql: 'SELECT start FROM encounters',
          date_column: 'start',
          period: 'month',
          value_column: null,
        },
        sql: 'SELECT start FROM encounters',
        query_number: 2,
        row_count: 12,
        elapsed_ms: 8,
      },
    ]);
    const row = element.querySelector('.step') as HTMLElement;
    expect(text(row.querySelector('.what'))).toBe('Computed a trend by month over 71 rows');
    expect(text(row.querySelector('.settings'))).toBe('date column: start · period: month');
    expect(row.querySelector('pre')?.textContent).toBe('SELECT start FROM encounters');
  });

  it('does not repeat the one thing a catalog lookup was asked for', async () => {
    const { element } = await render([
      {
        id: 1,
        kind: 'lookup_definition',
        detail: 'diabetes',
        status: 'ok',
        tool: 'lookup_definition',
        input: { name: 'diabetes' },
      },
    ]);
    expect(text(element.querySelector('.what'))).toBe('Looking up the definition of diabetes');
    expect(element.querySelector('.settings')).toBeNull();
  });

  it('still shows the steps of a conversation stored before steps had ids', async () => {
    const { element } = await render([
      { kind: 'lookup_definition', detail: 'diabetes' },
      { kind: 'sql', detail: 'SELECT 1' },
      { kind: 'sql_error', detail: 'UnsafeQueryError: nope' },
      { kind: 'sql_result', detail: '1 rows in 3 ms' },
    ]);
    const rows = [...element.querySelectorAll('.step')].map((row) => [
      text(row.querySelector('.what')),
      text(row.querySelector('pre, .error')),
    ]);
    expect(rows).toEqual([
      ['Looking up the definition of diabetes', ''],
      ['Running a query', 'SELECT 1'],
      ['A query failed, so the agent is correcting it', 'UnsafeQueryError: nope'],
      ['Query finished: 1 rows in 3 ms', ''],
    ]);
  });

  it('renders markup in reasoning, SQL, errors and rows as text', async () => {
    const injected = '<img src=x onerror="alert(1)"><script>alert(2)</script>';
    const { element } = await render([
      { ...PLAN, detail: injected },
      { ...TURN, detail: injected },
      { ...FAILED, sql: injected, error: injected },
      { ...RAN, sql: injected, columns: [injected, 'n'], preview: [[injected, 1]] },
    ]);
    expect(element.querySelector('img')).toBeNull();
    expect(element.querySelector('script')).toBeNull();
    expect(element.querySelector('.words')?.textContent).toBe(injected);
    expect(element.querySelector('.error')?.textContent).toBe(injected);
    expect(element.querySelector('td')?.textContent).toBe(injected);
  });
});

describe('steps', () => {
  it('replaces a step that is reported again and adds one that is new', () => {
    const running: Step = { ...RAN, status: 'running' };
    const first = mergeStep([PLAN], running);
    expect(first).toEqual([PLAN, running]);
    expect(mergeStep(first, RAN)).toEqual([PLAN, RAN]);
    expect(mergeStep(first, LATER)).toEqual([PLAN, running, LATER]);
  });

  it('adds every step that has no id, as steps were before they had them', () => {
    const old: Step = { kind: 'sql', detail: 'SELECT 1' };
    expect(mergeStep(mergeStep([], old), old)).toEqual([old, old]);
  });

  it('counts the queries that have finished, old steps and new', () => {
    expect(queriesRun([PLAN, TURN, FAILED, RAN, { ...RAN, id: 9, status: 'running' }])).toBe(1);
    expect(
      queriesRun([
        { kind: 'sql', detail: 'SELECT 1' },
        { kind: 'sql_result', detail: '1 rows in 3 ms' },
        { kind: 'analysis', detail: 'trend by month over 71 rows' },
        { id: 3, kind: 'analysis', detail: 'trend', status: 'error' },
      ]),
    ).toBe(2);
  });

  it('describes a step for someone waiting', () => {
    expect(describeStep(PLAN)).toBe('Thinking it through');
    expect(describeStep(TURN)).toBe('Asked for 2 queries');
    expect(describeStep({ ...RAN, status: 'running' })).toBe('Running a query');
    expect(
      describeStep({ id: 1, kind: 'analysis', detail: 'trend', tool: 'trend', status: 'running' }),
    ).toBe('Running a trend analysis');
    expect(describeResult({ ...RAN, row_count: 1, elapsed_ms: undefined })).toBe('1 row');
    expect(describeResult(PLAN)).toBe('');
  });
});
