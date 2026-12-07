import { Component, OnInit, computed, inject, signal } from '@angular/core';

import { AgentApi } from '../api/agent-api';
import { LimitPeriod, MyUsage } from '../api/types';
import { amountText, limitText, resetText, usedShare } from './limit-format';

const NUMBER = new Intl.NumberFormat('en-US');
const SO_FAR: Record<LimitPeriod, string> = {
  day: 'Today so far',
  week: 'This week so far',
  month: 'This month so far',
};
const MONTH = new Intl.DateTimeFormat('en-US', { month: 'long', year: 'numeric', timeZone: 'UTC' });

/** "$0.0019" for a small cost, "$1.24" for a larger one, so cheap models do not read as $0.00. */
export function dollars(value: number | null): string {
  if (value === null) {
    return 'unknown';
  }
  if (value === 0) {
    return '$0';
  }
  return value < 0.01 ? `$${value.toFixed(4)}` : `$${value.toFixed(2)}`;
}

/** What you have spent: this period against your limit, and this month by model. */
@Component({
  selector: 'app-usage-section',
  template: `
    <section class="settings-card" aria-labelledby="limit-title">
      <h2 id="limit-title">Your limit</h2>
      @if (usage(); as usage) {
        <p class="settings-lead">
          <span class="used">{{ amount(usage.used, usage.limit.unit) }}</span> of
          <span class="limit">{{ limit(usage.limit) }}</span> used.
          <span class="left">{{
            usage.remaining > 0
              ? amount(usage.remaining, usage.limit.unit) + ' left.'
              : 'None left.'
          }}</span>
          <span class="reset">It resets on {{ reset(usage.resets_at) }}.</span>
        </p>
        <div
          class="meter"
          [class.full]="usage.remaining <= 0"
          role="meter"
          aria-label="Your limit used"
          [attr.aria-valuenow]="usage.used"
          aria-valuemin="0"
          [attr.aria-valuemax]="usage.limit.amount"
          [attr.aria-valuetext]="
            amount(usage.used, usage.limit.unit) + ' of ' + limit(usage.limit) + ' used'
          "
        >
          <span [style.width.%]="share()"></span>
        </div>
        <p class="settings-hint note period">
          {{ soFar[usage.limit.period] }}: {{ count(usage.used_tokens) }} tokens, about
          {{ money(usage.used_cost_usd) }}.
        </p>
        @if (usage.held_tokens > 0) {
          <p class="settings-hint held">
            {{
              usage.limit.unit === 'usd'
                ? amount(usage.held_cost_usd, 'usd')
                : amount(usage.held_tokens, 'tokens')
            }}
            of what is used is held for a question still running, and is released when it finishes.
          </p>
        }
        <p class="settings-hint source">
          {{
            usage.personal_limit
              ? 'An admin set this limit for you.'
              : 'This is the limit for everyone without their own. An admin can change it.'
          }}
        </p>
      } @else if (failed()) {
        <p class="settings-status error" role="alert">Your usage could not be loaded.</p>
      } @else {
        <p class="settings-hint">Loading…</p>
      }
    </section>

    @if (usage(); as usage) {
      <section class="settings-card" aria-labelledby="month-title">
        <h2 id="month-title">{{ month() }}</h2>
        <p class="settings-lead">
          {{ usage.questions }} {{ usage.questions === 1 ? 'question' : 'questions' }} ·
          {{ count(usage.input_tokens) }} in and {{ count(usage.output_tokens) }} out tokens · about
          {{ money(usage.estimated_cost_usd) }}
        </p>
        @if (usage.by_model.length) {
          <div class="scroll">
            <table>
              <thead>
                <tr>
                  <th scope="col">Model</th>
                  <th scope="col" class="num">Questions</th>
                  <th scope="col" class="num">Tokens in</th>
                  <th scope="col" class="num">Tokens out</th>
                  <th scope="col" class="num">Estimated cost</th>
                </tr>
              </thead>
              <tbody>
                @for (row of usage.by_model; track row.model) {
                  <tr>
                    <td>{{ row.label }}</td>
                    <td class="num">{{ row.questions }}</td>
                    <td class="num">{{ count(row.input_tokens) }}</td>
                    <td class="num">{{ count(row.output_tokens) }}</td>
                    <td class="num">{{ money(row.estimated_cost_usd) }}</td>
                  </tr>
                }
              </tbody>
            </table>
          </div>
        } @else {
          <p class="settings-hint">No questions yet this month.</p>
        }
        <p class="settings-hint note">
          Costs are estimates at each model's list price. A question that failed or was stopped
          counts for what it used, and deleting a conversation does not take its cost away.
        </p>
      </section>
    }
  `,
  styles: `
    .meter {
      height: 0.5rem;
      overflow: hidden;
      border-radius: var(--radius-full);
      background: var(--chip);
    }
    .meter span {
      display: block;
      height: 100%;
      border-radius: inherit;
      background: var(--accent);
    }
    .meter.full span {
      background: var(--danger);
    }
    .used,
    .limit {
      color: var(--text);
      font-weight: var(--weight-medium);
    }
    /* The only two neighbours with no text between them, where the space would be dropped. */
    .reset {
      margin-left: var(--space-1);
    }
    .scroll {
      overflow-x: auto;
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
    }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: var(--text-sm);
    }
    th,
    td {
      padding: var(--space-2) var(--space-3);
      text-align: left;
      white-space: nowrap;
    }
    th {
      background: var(--surface-2);
      color: var(--text-muted);
      font-weight: var(--weight-medium);
    }
    tbody tr + tr td {
      border-top: 1px solid var(--border);
    }
    .num {
      text-align: right;
      font-variant-numeric: tabular-nums;
    }
    .note {
      margin-top: var(--space-3);
    }
  `,
})
export class UsageSection implements OnInit {
  private readonly api = inject(AgentApi);

  protected readonly usage = signal<MyUsage | null>(null);
  protected readonly failed = signal(false);
  protected readonly count = (value: number) => NUMBER.format(value);
  protected readonly money = dollars;
  protected readonly soFar = SO_FAR;
  protected readonly amount = amountText;
  protected readonly limit = limitText;
  protected readonly reset = resetText;
  protected readonly share = computed(() => {
    const usage = this.usage();
    return usage ? usedShare(usage) : 0;
  });
  protected readonly month = computed(() => {
    const usage = this.usage();
    return usage ? `This month, ${MONTH.format(new Date(usage.month_start + 'T00:00:00Z'))}` : '';
  });

  async ngOnInit(): Promise<void> {
    try {
      this.usage.set(await this.api.myUsage());
    } catch {
      this.failed.set(true);
    }
  }
}
