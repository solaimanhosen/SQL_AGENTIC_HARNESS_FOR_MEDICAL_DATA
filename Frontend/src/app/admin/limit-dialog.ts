import { DIALOG_DATA, Dialog, DialogRef } from '@angular/cdk/dialog';
import { Component, Injectable, computed, inject, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { LimitPeriod, LimitUnit, UsageLimit } from '../api/types';
import { PERIOD_LABELS, UNIT_LABELS, limitProblem, limitText } from '../account/limit-format';

export interface LimitDialogOptions {
  title: string;
  /** Plain text: who the limit is for and what happens without one. */
  message: string;
  /** The limit set now, or null when none is and `inForce` applies instead. */
  current: UsageLimit | null;
  /** What applies while none is set. The form starts from it. */
  inForce: UsageLimit;
  /** The button that removes the limit, shown only when one is set. */
  clearLabel: string;
}

/** What the person chose: a limit to set, or null to remove the one that is set. */
export type LimitChoice = { limit: UsageLimit | null };

const UNITS: LimitUnit[] = ['usd', 'tokens'];
const PERIODS: LimitPeriod[] = ['day', 'week', 'month'];

/**
 * Sets a usage limit: an amount of US dollars or tokens per day, week or month. The CDK
 * dialog traps focus, closes on Escape and returns focus to what opened it. The service
 * checks the amount again; this only saves a round trip for an amount it would refuse.
 */
@Component({
  selector: 'app-limit-dialog',
  template: `
    <form class="dialog" (submit)="save($event)">
      <h2 id="limit-dialog-title">{{ options.title }}</h2>
      <p id="limit-dialog-message">{{ options.message }}</p>
      <div class="row">
        <div class="cell amount">
          <label for="limit-amount">Amount</label>
          <input
            id="limit-amount"
            class="field"
            type="number"
            inputmode="decimal"
            [step]="unit() === 'usd' ? 0.01 : 1000"
            min="0"
            cdkFocusInitial
            [value]="amount()"
            (input)="amount.set($any($event.target).value)"
            [attr.aria-invalid]="problem() ? 'true' : null"
            aria-describedby="limit-preview"
          />
        </div>
        <div class="cell">
          <label for="limit-unit">In</label>
          <select
            id="limit-unit"
            class="field"
            [value]="unit()"
            (change)="unit.set($any($event.target).value)"
          >
            @for (choice of units; track choice) {
              <option [value]="choice" [selected]="choice === unit()">
                {{ unitLabels[choice] }}
              </option>
            }
          </select>
        </div>
        <div class="cell">
          <label for="limit-period">Per</label>
          <select
            id="limit-period"
            class="field"
            [value]="period()"
            (change)="period.set($any($event.target).value)"
          >
            @for (choice of periods; track choice) {
              <option [value]="choice" [selected]="choice === period()">
                {{ periodLabels[choice] }}
              </option>
            }
          </select>
        </div>
      </div>
      <p id="limit-preview" class="preview" [class.bad]="problem()" role="status">
        {{ problem() ?? preview() }}
      </p>
      <p class="hint">Periods are calendar periods in UTC. A week starts on Monday.</p>
      <div class="actions">
        @if (options.current) {
          <button type="button" class="ghost clear" (click)="ref.close({ limit: null })">
            {{ options.clearLabel }}
          </button>
        }
        <button type="button" class="secondary" (click)="ref.close()">Cancel</button>
        <button type="submit" [disabled]="problem() !== null">Save</button>
      </div>
    </form>
  `,
  styles: `
    .dialog {
      width: min(30rem, calc(100vw - 2 * var(--space-4)));
      padding: var(--space-5);
      border: 1px solid var(--border);
      border-radius: var(--radius-xl);
      background: var(--surface);
      box-shadow: var(--shadow-3);
    }
    h2 {
      margin: 0 0 var(--space-2);
      font-size: var(--text-lg);
      overflow-wrap: anywhere;
    }
    p {
      margin: 0;
      color: var(--text-muted);
      font-size: var(--text-sm);
    }
    .row {
      display: grid;
      grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr) minmax(0, 1fr);
      gap: var(--space-3);
      margin-top: var(--space-4);
    }
    .cell {
      display: grid;
      gap: var(--space-1);
      min-width: 0;
    }
    label {
      font-size: var(--text-sm);
      font-weight: var(--weight-medium);
    }
    .field {
      width: 100%;
      min-width: 0;
    }
    select.field {
      appearance: auto;
    }
    .preview {
      margin-top: var(--space-3);
      color: var(--text);
    }
    .preview:not(.bad) {
      font-weight: var(--weight-medium);
    }
    .preview.bad {
      color: var(--danger);
    }
    .hint {
      margin-top: var(--space-1);
      color: var(--text-subtle);
      font-size: var(--text-xs);
    }
    .actions {
      display: flex;
      flex-wrap: wrap;
      justify-content: flex-end;
      gap: var(--space-2);
      margin-top: var(--space-5);
    }
    .clear {
      margin-right: auto;
    }
    @media (max-width: 26rem) {
      .row {
        grid-template-columns: minmax(0, 1fr);
      }
    }
  `,
})
export class LimitDialog {
  protected readonly options = inject<LimitDialogOptions>(DIALOG_DATA);
  protected readonly ref = inject<DialogRef<LimitChoice>>(DialogRef);

  protected readonly units = UNITS;
  protected readonly periods = PERIODS;
  protected readonly unitLabels = UNIT_LABELS;
  protected readonly periodLabels = PERIOD_LABELS;

  private readonly start = this.options.current ?? this.options.inForce;
  protected readonly unit = signal<LimitUnit>(this.start.unit);
  protected readonly period = signal<LimitPeriod>(this.start.period);
  /** As typed, so a half-written number is not rewritten under the cursor. */
  protected readonly amount = signal(String(this.start.amount));

  private readonly value = computed(() => {
    const text = this.amount().trim();
    return text === '' ? Number.NaN : Number(text);
  });
  protected readonly problem = computed(() => limitProblem(this.unit(), this.value()));
  protected readonly preview = computed(() =>
    limitText({ unit: this.unit(), amount: this.value(), period: this.period() }),
  );

  protected save(event: Event): void {
    event.preventDefault();
    if (this.problem() === null) {
      this.ref.close({ limit: { unit: this.unit(), amount: this.value(), period: this.period() } });
    }
  }
}

@Injectable({ providedIn: 'root' })
export class LimitEditor {
  private readonly dialog = inject(Dialog);

  /** Resolves with the choice, or undefined if the dialog was cancelled. */
  ask(options: LimitDialogOptions): Promise<LimitChoice | undefined> {
    const ref = this.dialog.open<LimitChoice>(LimitDialog, {
      data: options,
      ariaModal: true,
      ariaLabelledBy: 'limit-dialog-title',
      ariaDescribedBy: 'limit-dialog-message',
      backdropClass: 'dialog-backdrop',
    });
    return firstValueFrom(ref.closed);
  }
}
