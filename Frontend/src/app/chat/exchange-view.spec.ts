import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';

import { AgentApi, ApiError } from '../api/agent-api';
import { Step } from '../api/types';
import { answerFixture } from '../testing/fixtures';
import { Exchange } from './chat-store';
import { ExchangeView } from './exchange-view';
import { Exporter } from './export';

const STEPS: Step[] = [
  { id: 1, kind: 'reasoning', detail: 'Count the patients.', status: 'ok' },
  { id: 2, kind: 'sql', detail: 'SELECT 1', status: 'ok', sql: 'SELECT 1', tool: 'run_sql' },
];

async function render(exchange: Partial<Exchange>) {
  TestBed.configureTestingModule({
    providers: [
      { provide: Exporter, useValue: { save: vi.fn(), saveCsv: vi.fn(), copy: vi.fn() } },
      { provide: AgentApi, useValue: { report: vi.fn() } },
      // The card for a question stopped by a usage limit links to the account page.
      provideRouter([]),
    ],
  });
  const fixture = TestBed.createComponent(ExchangeView);
  const whole: Exchange = {
    id: 1,
    question: 'How many?',
    status: 'working',
    steps: STEPS,
    ...exchange,
  };
  fixture.componentRef.setInput('exchange', whole);
  await fixture.whenStable();
  const element = fixture.nativeElement as HTMLElement;
  return { fixture, element, whole };
}

/** True when `first` comes before `second` on the page. */
function precedes(first: Element | null, second: Element | null): boolean {
  return Boolean(
    first && second && first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING,
  );
}

describe('ExchangeView', () => {
  it('shows the steps open above the draft while the agent works', async () => {
    const { element } = await render({ draft: { headline: 'Eight patients', findings: [] } });
    const panel = element.querySelector('app-steps-panel details') as HTMLDetailsElement;
    expect(panel.open).toBe(true);
    expect(precedes(panel, element.querySelector('.card.working'))).toBe(true);
    expect(element.querySelector('.now')?.textContent).toContain('Writing the answer');
  });

  it('keeps the same panel, now closed, above the answer', async () => {
    const { fixture, element, whole } = await render({});
    const panel = element.querySelector('app-steps-panel details') as HTMLDetailsElement;

    fixture.componentRef.setInput('exchange', {
      ...whole,
      status: 'answered',
      answer: answerFixture(),
    });
    await fixture.whenStable();

    expect(element.querySelector('app-steps-panel details')).toBe(panel);
    expect(panel.open).toBe(false);
    expect(precedes(panel, element.querySelector('app-answer-view .headline'))).toBe(true);
    expect(element.querySelectorAll('app-steps-panel').length).toBe(1);
  });

  it('keeps the panel open through the answer when the person opened it themselves', async () => {
    const { fixture, element, whole } = await render({});
    const panel = element.querySelector('app-steps-panel details') as HTMLDetailsElement;
    (panel.querySelector('summary') as HTMLElement).click();
    (panel.querySelector('summary') as HTMLElement).click();
    await fixture.whenStable();

    fixture.componentRef.setInput('exchange', {
      ...whole,
      status: 'answered',
      answer: answerFixture(),
    });
    await fixture.whenStable();
    expect(panel.open).toBe(true);
  });

  it('still shows the steps taken when the question failed', async () => {
    const { element } = await render({
      status: 'failed',
      error: new ApiError(422, 'agent', 'The agent was stopped.'),
    });
    const panel = element.querySelector('app-steps-panel details') as HTMLDetailsElement;
    expect(panel.open).toBe(false);
    expect(panel.querySelectorAll('.step').length).toBe(2);
    expect(precedes(panel, element.querySelector('.card.failed'))).toBe(true);
  });

  it('counts the queries that have finished beside the latest step', async () => {
    const { element } = await render({
      steps: [
        ...STEPS,
        { id: 3, kind: 'sql', detail: 'SELECT 2', status: 'running', sql: 'SELECT 2' },
      ],
    });
    const [, latest, count] = [...element.querySelectorAll('.now span')].map((part) =>
      (part.textContent ?? '').replace(/\s+/g, ' ').trim(),
    );
    expect(latest).toBe('Running a query');
    expect(count).toBe('· 1 query run');
  });

  it('points to your usage, not to asking again, when your limit stopped the question', async () => {
    const message =
      'You have used your limit of $5.00 per month. It resets on 1 January 2027 at 00:00 UTC.';
    const { element } = await render({
      status: 'failed',
      error: new ApiError(429, 'user_budget', message),
    });
    const card = element.querySelector('.card.failed')!;
    expect(card.querySelector('p')?.textContent).toBe(message);
    expect(card.querySelector('button')).toBeNull();
    const link = card.querySelector('a.usage-link') as HTMLAnchorElement;
    expect(link.textContent?.trim()).toBe('See your usage');
    expect(link.getAttribute('href')).toBe('/account?tab=usage');
  });

  it('still offers to try again after any other failure', async () => {
    const { element } = await render({
      status: 'failed',
      error: new ApiError(429, 'daily_budget', 'The service has used its model budget for today.'),
    });
    expect(element.querySelector('.card.failed button')?.textContent?.trim()).toBe('Try again');
    expect(element.querySelector('.card.failed a')).toBeNull();
  });

  it('passes the caveats setting to the answer, and shows them unless told otherwise', async () => {
    const { fixture, element } = await render({ status: 'answered', answer: answerFixture() });
    expect(element.querySelector('app-answer-view .caveats')?.textContent).toContain(
      'Small cohort.',
    );

    fixture.componentRef.setInput('showCaveats', false);
    await fixture.whenStable();
    expect(element.querySelector('app-answer-view .caveats')).toBeNull();
    expect(element.querySelector('app-answer-view .definitions')).toBeNull();
    expect(element.querySelector('app-answer-view app-query-list')).toBeNull();
    expect(element.querySelector('app-answer-view .headline')).not.toBeNull();
    // The steps, which hold each query's SQL, stay above the answer.
    expect(element.querySelector('app-steps-panel details')).not.toBeNull();
  });
});
