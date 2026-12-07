import { Component, OnInit, computed, inject, signal } from '@angular/core';

import { ApiError } from '../api/agent-api';
import { AdminUsage, AdminUsagePerson } from '../api/admin-types';
import { amountText, limitText, resetText, usedShare } from '../account/limit-format';
import { dollars } from '../account/usage-section';
import { Toasts } from '../ui/toasts';
import { AdminApi } from './admin-api';
import { count } from './format';
import { LimitEditor } from './limit-dialog';

const MONTH = new Intl.DateTimeFormat('en-US', { month: 'long', year: 'numeric', timeZone: 'UTC' });

/**
 * What each person has spent against their limit, the limit everyone without their own is
 * held to, and the place to change either. Numbers and who they belong to: never anyone's
 * questions.
 */
@Component({
  selector: 'app-admin-usage-section',
  template: `
    @if (problem(); as text) {
      <p class="settings-status error" role="alert">{{ text }}</p>
    }

    <section class="settings-card" aria-labelledby="default-title">
      <h2 id="default-title">Default limit</h2>
      <p class="settings-lead">
        What each person may spend on the model. Everyone without a limit of their own is held to
        this one. A question is refused before it starts when the limit has no room for it, and one
        that reaches the limit part-way is ended before its next model call.
      </p>
      @if (usage(); as usage) {
        <div class="default">
          <p class="in-force">{{ limit(usage.default.usage_limit_in_force) }}</p>
          <button type="button" class="secondary" (click)="editDefault()">Change</button>
        </div>
        <p class="settings-hint source">
          {{
            usage.default.usage_limit_default
              ? 'Set here by an admin.'
              : 'Not set here, so the daily token budget from Backend/.env applies (SQL_AGENT_USER_DAILY_TOKEN_BUDGET).'
          }}
        </p>
      } @else if (!problem()) {
        <p class="settings-hint">Loading…</p>
      }
    </section>

    @if (usage(); as usage) {
      <section class="settings-card" aria-labelledby="usage-title">
        <div class="head">
          <div>
            <h2 id="usage-title">Usage by person</h2>
            <p class="settings-lead">
              {{ month() }}: {{ count(usage.month_questions) }}
              {{ usage.month_questions === 1 ? 'question' : 'questions' }} ·
              {{ count(usage.month_tokens) }} tokens · about
              {{ money(usage.month_cost_usd) }} across everyone.
            </p>
          </div>
          <label class="visually-hidden" for="usage-search">Find a person</label>
          <input
            id="usage-search"
            class="field search"
            placeholder="Find by name or email"
            [value]="query()"
            (input)="query.set($any($event.target).value)"
          />
        </div>
        <div class="data-table">
          <table>
            <thead>
              <tr>
                <th scope="col">Person</th>
                <th scope="col">Limit</th>
                <th scope="col">Used this period</th>
                <th scope="col">This month</th>
              </tr>
            </thead>
            <tbody>
              @for (person of shown(); track person.id) {
                <tr [class.off]="person.disabled">
                  <td class="person">
                    <span class="name">{{ person.name || person.email }}</span>
                    @if (person.name) {
                      <span class="detail">{{ person.email }}</span>
                    }
                    @if (person.role === 'admin' || person.disabled) {
                      <span class="detail">{{ person.disabled ? 'Disabled' : 'Admin' }}</span>
                    }
                  </td>
                  <td class="limit">
                    <span class="amount">{{ limit(person.limit) }}</span>
                    <span class="whose">
                      <span class="state" [class.busy]="person.personal_limit">{{
                        person.personal_limit ? 'Own' : 'Default'
                      }}</span>
                      <button
                        type="button"
                        class="ghost sm"
                        [attr.aria-label]="'Set the limit for ' + person.email"
                        (click)="editPerson(person)"
                      >
                        Set limit
                      </button>
                    </span>
                  </td>
                  <td class="used">
                    <span class="amount">{{ amount(person.used, person.limit.unit) }}</span>
                    <span
                      class="meter"
                      [class.full]="person.remaining <= 0"
                      role="meter"
                      [attr.aria-label]="'Limit used by ' + person.email"
                      [attr.aria-valuenow]="person.used"
                      aria-valuemin="0"
                      [attr.aria-valuemax]="person.limit.amount"
                      [attr.aria-valuetext]="
                        amount(person.used, person.limit.unit) + ' of ' + limit(person.limit)
                      "
                      ><span [style.width.%]="share(person)"></span
                    ></span>
                    <span class="detail resets">Resets {{ reset(person.resets_at) }}</span>
                  </td>
                  <td class="month">
                    <span class="amount">{{ money(person.month_cost_usd) }}</span>
                    <span class="detail questions"
                      >{{ count(person.month_questions) }}
                      {{ person.month_questions === 1 ? 'question' : 'questions' }}</span
                    >
                    <span class="detail tokens">{{ count(person.month_tokens) }} tokens</span>
                  </td>
                </tr>
              } @empty {
                <tr>
                  <td colspan="4" class="none">No one matches "{{ query() }}".</td>
                </tr>
              }
            </tbody>
          </table>
        </div>
        <p class="settings-hint note">
          Costs are estimates at each model's list price, recorded with every model call. A question
          that failed or was stopped counts for what it used.
        </p>
      </section>
    }
  `,
  styles: `
    .default {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: var(--space-3);
    }
    .in-force {
      margin: 0;
      font-size: var(--text-lg);
      font-weight: var(--weight-semibold);
    }
    .source {
      margin-top: var(--space-2);
      overflow-wrap: anywhere;
    }
    .head {
      display: flex;
      flex-wrap: wrap;
      align-items: flex-start;
      justify-content: space-between;
      gap: var(--space-3);
    }
    .search {
      width: min(18rem, 100%);
      min-height: 2rem;
      font-size: var(--text-sm);
    }
    /* Cells wrap, so the four columns fit their card without scrolling sideways. */
    td {
      vertical-align: top;
    }
    .person,
    .limit,
    .used,
    .month {
      white-space: normal;
      overflow-wrap: break-word;
    }
    .person {
      min-width: 9rem;
    }
    .limit,
    .month {
      min-width: 7rem;
    }
    .used {
      min-width: 8rem;
    }
    .name {
      display: block;
      font-weight: var(--weight-medium);
    }
    .detail {
      display: block;
      color: var(--text-subtle);
      font-size: var(--text-xs);
    }
    .amount {
      display: block;
      font-variant-numeric: tabular-nums;
    }
    .whose {
      display: flex;
      align-items: center;
      white-space: nowrap;
      gap: var(--space-2);
      margin-top: var(--space-1);
    }
    .resets {
      margin-top: var(--space-1);
    }
    .meter {
      display: block;
      height: 0.375rem;
      margin-top: var(--space-1);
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
    tr.off td {
      color: var(--text-subtle);
    }
    .none {
      color: var(--text-subtle);
      text-align: center;
    }
    .note {
      margin-top: var(--space-3);
    }
  `,
})
export class AdminUsageSection implements OnInit {
  private readonly admin = inject(AdminApi);
  private readonly editor = inject(LimitEditor);
  private readonly toasts = inject(Toasts);

  protected readonly usage = signal<AdminUsage | null>(null);
  protected readonly query = signal('');
  protected readonly problem = signal<string | null>(null);
  protected readonly count = count;
  protected readonly money = dollars;
  protected readonly amount = amountText;
  protected readonly limit = limitText;
  protected readonly reset = resetText;
  protected readonly share = usedShare;

  protected readonly month = computed(() => {
    const usage = this.usage();
    return usage ? MONTH.format(new Date(usage.month_start + 'T00:00:00Z')) : '';
  });
  protected readonly shown = computed(() => {
    const people = this.usage()?.people ?? [];
    const text = this.query().trim().toLowerCase();
    return text
      ? people.filter((person) => (person.name + ' ' + person.email).toLowerCase().includes(text))
      : people;
  });

  ngOnInit(): void {
    void this.load();
  }

  protected async editDefault(): Promise<void> {
    const usage = this.usage();
    if (!usage) {
      return;
    }
    const choice = await this.editor.ask({
      title: 'Default limit',
      message:
        'Everyone without a limit of their own is held to this. It applies from the next question each person asks.',
      current: usage.default.usage_limit_default,
      inForce: usage.default.usage_limit_in_force,
      clearLabel: 'Use the budget from .env',
    });
    if (!choice) {
      return;
    }
    await this.save(
      () => this.admin.changeSettings({ usage_limit_default: choice.limit }),
      choice.limit
        ? 'The default limit is ' + limitText(choice.limit) + '.'
        : 'The default limit was removed.',
    );
  }

  protected async editPerson(person: AdminUsagePerson): Promise<void> {
    const usage = this.usage();
    if (!usage) {
      return;
    }
    const choice = await this.editor.ask({
      title: 'Limit for ' + person.email,
      message: person.personal_limit
        ? 'They have a limit of their own. Without one they follow the default, ' +
          limitText(usage.default.usage_limit_in_force) +
          '.'
        : 'They follow the default now. A limit set here is theirs alone, whatever the default becomes.',
      current: person.personal_limit ? person.limit : null,
      inForce: usage.default.usage_limit_in_force,
      clearLabel: 'Follow the default',
    });
    if (!choice) {
      return;
    }
    await this.save(
      () => this.admin.changeUser(person.id, { limit: choice.limit }),
      choice.limit
        ? person.email + ' is limited to ' + limitText(choice.limit) + '.'
        : person.email + ' follows the default again.',
    );
  }

  private async save(change: () => Promise<unknown>, done: string): Promise<void> {
    this.problem.set(null);
    try {
      await change();
      await this.load();
      this.toasts.show(done);
    } catch (error) {
      this.problem.set(error instanceof ApiError ? error.message : 'It could not be changed.');
    }
  }

  private async load(): Promise<void> {
    try {
      this.usage.set(await this.admin.usage());
    } catch {
      this.problem.set('The usage could not be loaded.');
    }
  }
}
