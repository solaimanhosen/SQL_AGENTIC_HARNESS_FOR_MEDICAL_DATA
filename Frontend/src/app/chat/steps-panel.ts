import { Component, computed, input, signal } from '@angular/core';

import { Step } from '../api/types';
import { ResultTable } from './result-table';
import { describeResult, describeStep } from './steps';

/**
 * What an analysis was asked to compute, on a line of its own. Its statement is shown in
 * full beside it, and the other tools take one argument, which their label already says.
 */
function settings(step: Step): string {
  if (step.kind !== 'analysis') {
    return '';
  }
  return Object.entries(step.input ?? {})
    .filter(([name, value]) => name !== 'sql' && name !== 'query' && value !== null && value !== '')
    .map(([name, value]) => `${name.replaceAll('_', ' ')}: ${String(value)}`)
    .join(' · ');
}

/**
 * Everything the agent did for one question, in order: each model call, the summaries of its
 * thinking, and every tool call with its input, its SQL in full and the first rows that
 * came back, or the error and the retry that followed.
 *
 * It sits above the answer. It is open while the agent works, so the steps can be followed
 * as they happen, and closes when the answer arrives, unless the person has opened or closed
 * it themselves, which is then left alone.
 *
 * SQL, row counts and rows are the service's own record of what ran. The model's thinking
 * and notes are its own account, checked against nothing, and are labelled as that.
 * Everything is rendered as text.
 */
@Component({
  selector: 'app-steps-panel',
  imports: [ResultTable],
  template: `
    @if (steps().length) {
      <details class="log" [open]="open()">
        <summary (click)="choose($event)">
          <span class="title">Steps</span>
          <span class="count">{{ steps().length }}</span>
        </summary>
        @if (hasWords()) {
          <p class="about">
            Plans and reasoning are the model's own summary and are not checked. The SQL, the row
            counts and the rows are what actually ran.
          </p>
        }
        <ol class="steps">
          @for (step of steps(); track step.id ?? $index) {
            <li [class]="'step ' + step.kind" [class.bad]="failed(step)">
              <p class="line">
                <span class="what">{{ label(step, $index) }}</span>
                @if (step.retry) {
                  <span class="mark retry">Retry {{ step.retry }}</span>
                }
                @if (step.status === 'running') {
                  <span class="mark running">Running</span>
                }
                @if (step.kind === 'turn' && step.input_tokens !== undefined) {
                  <span class="tokens"
                    >{{ count(step.input_tokens) }} input and
                    {{ count(step.output_tokens ?? 0) }} output tokens</span
                  >
                }
              </p>
              @if (step.kind === 'reasoning' || step.kind === 'note') {
                <p class="words">{{ step.detail }}</p>
              }
              @if (settingsOf(step); as line) {
                <p class="settings">{{ line }}</p>
              }
              @if (sqlOf(step); as sql) {
                <pre><code>{{ sql }}</code></pre>
              }
              @if (resultOf(step); as result) {
                <p class="result">{{ result }}</p>
              }
              @if (step.preview?.length && step.columns?.length) {
                <app-result-table
                  [columns]="step.columns!"
                  [rows]="step.preview!"
                  [label]="'First rows of ' + label(step, $index).toLowerCase()"
                />
                @if ((step.row_count ?? 0) > step.preview!.length) {
                  <p class="more">
                    The first {{ step.preview!.length }} of {{ step.row_count }} rows. The rest are
                    with the answer's SQL.
                  </p>
                }
              }
              @if (errorOf(step); as error) {
                <p class="error">{{ error }}</p>
              }
            </li>
          }
        </ol>
      </details>
    }
  `,
  styles: `
    :host {
      display: block;
      min-width: 0;
    }
    .log {
      padding: var(--space-2-5) var(--space-4);
      border: 1px solid var(--border);
      border-radius: var(--radius-lg);
      background: var(--surface);
      overflow-wrap: anywhere;
    }
    summary {
      width: fit-content;
      color: var(--text-muted);
      font-size: var(--text-sm);
      font-weight: var(--weight-medium);
      cursor: pointer;
    }
    summary:hover {
      color: var(--text);
    }
    .count {
      margin-left: var(--space-1-5);
      padding: 0 var(--space-1-5);
      border-radius: var(--radius-sm);
      background: var(--chip);
      font-size: var(--text-xs);
      font-variant-numeric: tabular-nums;
    }
    .about {
      margin: var(--space-2) 0 0;
      color: var(--text-muted);
      font-size: var(--text-xs);
    }
    .steps {
      display: grid;
      grid-template-columns: minmax(0, 1fr);
      gap: var(--space-2-5);
      margin: var(--space-2-5) 0 var(--space-1);
      padding-left: var(--space-6);
      font-size: var(--text-sm);
      color: var(--text-muted);
    }
    .step {
      min-width: 0;
    }
    p {
      margin: 0;
    }
    .line {
      display: flex;
      flex-wrap: wrap;
      align-items: baseline;
      gap: var(--space-2);
    }
    .sql .what,
    .analysis .what,
    .describe_table .what,
    .lookup_definition .what {
      color: var(--text);
    }
    .mark {
      padding: 0 var(--space-1-5);
      border: 1px solid var(--border);
      border-radius: var(--radius-sm);
      font-size: var(--text-xs);
    }
    .retry {
      border-color: color-mix(in srgb, var(--warning-text) 40%, var(--border));
      color: var(--warning-text);
    }
    .tokens,
    .result,
    .settings,
    .more {
      font-size: var(--text-xs);
    }
    .words {
      margin-top: var(--space-1);
      padding-left: var(--space-3);
      border-left: 3px solid var(--border);
      white-space: pre-wrap;
    }
    .settings,
    .result,
    .more,
    pre {
      margin-top: var(--space-1);
    }
    .bad .what,
    .error {
      color: var(--warning-text);
    }
    .error {
      margin-top: var(--space-1);
    }
  `,
})
export class StepsPanel {
  readonly steps = input.required<Step[]>();
  /** True while the agent is still answering, which is when the panel opens by itself. */
  readonly working = input(false);

  /** What the person last chose by opening or closing the panel, if they have. */
  private readonly chosen = signal<boolean | null>(null);
  protected readonly open = computed(() => this.chosen() ?? this.working());
  protected readonly hasWords = computed(() =>
    this.steps().some((step) => step.kind === 'reasoning' || step.kind === 'note'),
  );
  /** Where the first tool call is. Thinking before it is the plan. */
  private readonly firstTool = computed(() => {
    const at = this.steps().findIndex((step) => step.tool !== undefined);
    return at < 0 ? Infinity : at;
  });

  protected label(step: Step, index: number): string {
    if (step.kind === 'reasoning') {
      return index < this.firstTool() ? 'Plan' : 'Reasoning';
    }
    return step.kind === 'note' ? 'Note' : describeStep(step);
  }

  protected failed(step: Step): boolean {
    return step.status === 'error' || step.kind === 'sql_error';
  }

  protected sqlOf(step: Step): string {
    // A step from before steps had ids kept its statement in `detail`.
    return step.sql ?? (step.kind === 'sql' ? step.detail : '');
  }

  protected errorOf(step: Step): string {
    return step.error ?? (step.kind === 'sql_error' ? step.detail : '');
  }

  /** A token count with its thousands marked, such as 9,150. */
  protected count(tokens: number): string {
    return tokens.toLocaleString('en-US');
  }

  protected readonly resultOf = describeResult;
  protected readonly settingsOf = settings;

  /**
   * The person opened or closed the panel, by pointer or by keyboard, which both arrive as a
   * click on the summary. The browser's own toggling is stopped, so the panel is only ever
   * as `open` says. Its `toggle` event cannot be used for this: it also fires, later, when
   * the panel opens and closes by itself, and would be taken for a choice.
   */
  protected choose(event: Event): void {
    event.preventDefault();
    this.chosen.set(!this.open());
  }
}
