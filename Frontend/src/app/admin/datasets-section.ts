import { Component, OnInit, computed, inject, signal } from '@angular/core';

import { ApiError } from '../api/agent-api';
import { AdminDataset } from '../api/admin-types';
import { Confirm } from '../ui/confirm-dialog';
import { AdminApi } from './admin-api';
import { count } from './format';

/**
 * The datasets the service can answer from, and the switch between them. Each person sees only
 * the active dataset's conversations; the others are kept and return when it is active again.
 */
@Component({
  selector: 'app-datasets-section',
  template: `
    <section class="settings-card" aria-labelledby="datasets-title">
      <h2 id="datasets-title">Datasets</h2>
      <p class="settings-lead">
        Everyone's questions are answered from the active dataset, and everyone's chat list shows
        only its conversations. Switching deletes nothing: the other dataset's conversations are
        kept and come back when you switch back. Switch while no one is asking questions.
      </p>
      @if (status(); as text) {
        <p class="settings-status" [class.ok]="!failed()" [class.error]="failed()" role="status">
          {{ text }}
        </p>
      }
      <ul class="datasets">
        @for (dataset of datasets(); track dataset.id) {
          <li class="dataset" [class.current]="dataset.active">
            <div class="dataset-head">
              <h3>{{ dataset.label }}</h3>
              @if (dataset.active) {
                <span class="state good">Active</span>
              } @else if (!dataset.available) {
                <span class="state bad">Unavailable</span>
              }
            </div>
            <p class="description">{{ dataset.description }}</p>
            <dl class="facts">
              <div>
                <dt>Tables</dt>
                <dd>{{ count(dataset.tables) }}</dd>
              </div>
              <div>
                <dt>Data as of</dt>
                <dd>{{ dataset.as_of ?? '–' }}</dd>
              </div>
              <div>
                <dt>Conversations</dt>
                <dd>{{ count(dataset.conversations) }}</dd>
              </div>
            </dl>
            @if (dataset.problem) {
              <p class="problem">{{ dataset.problem }}</p>
            }
            @if (!dataset.active) {
              <button
                type="button"
                class="secondary switch"
                [disabled]="busy() || !dataset.available"
                (click)="activate(dataset)"
              >
                Switch to this dataset
              </button>
            }
          </li>
        }
      </ul>
    </section>
  `,
  styles: `
    .datasets {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(min(100%, 18rem), 1fr));
      gap: var(--space-4);
      margin: var(--space-4) 0 0;
      padding: 0;
      list-style: none;
    }
    .dataset {
      display: flex;
      flex-direction: column;
      gap: var(--space-3);
      min-width: 0;
      padding: var(--space-4);
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
      background: var(--surface-2);
    }
    .dataset.current {
      border-color: var(--accent);
    }
    .dataset-head {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: var(--space-2);
    }
    h3 {
      margin: 0;
      font-size: var(--text-md);
    }
    .description,
    .problem {
      margin: 0;
      font-size: var(--text-sm);
      overflow-wrap: anywhere;
    }
    .description {
      color: var(--text-muted);
    }
    .problem {
      color: var(--danger);
    }
    .facts {
      display: flex;
      flex-wrap: wrap;
      gap: var(--space-4);
      margin: 0;
      font-size: var(--text-sm);
    }
    dt {
      color: var(--text-subtle);
      font-size: var(--text-xs);
    }
    dd {
      margin: 0;
      font-weight: var(--weight-medium);
    }
    .switch {
      align-self: flex-start;
      margin-top: auto;
    }
  `,
})
export class DatasetsSection implements OnInit {
  private readonly admin = inject(AdminApi);
  private readonly confirm = inject(Confirm);

  protected readonly datasets = signal<AdminDataset[]>([]);
  protected readonly busy = signal(false);
  protected readonly status = signal<string | null>(null);
  protected readonly failed = signal(false);
  protected readonly count = count;
  private readonly current = computed(() => this.datasets().find((dataset) => dataset.active));

  ngOnInit(): void {
    void this.load();
  }

  protected async activate(dataset: AdminDataset): Promise<void> {
    const current = this.current();
    const kept = current
      ? ` The ${count(current.conversations)} conversations on ${current.label} are kept, and return when you switch back.`
      : '';
    const confirmed = await this.confirm.ask({
      title: `Switch to ${dataset.label}?`,
      message: `Everyone's new questions will be answered from ${dataset.label}, and chat lists will show only its ${count(dataset.conversations)} conversations.${kept}`,
      confirm: 'Switch',
    });
    if (!confirmed) {
      return;
    }
    this.busy.set(true);
    try {
      await this.admin.activateDataset(dataset.id);
      this.status.set(`Questions are now answered from ${dataset.label}.`);
      this.failed.set(false);
    } catch (error) {
      this.status.set(
        error instanceof ApiError ? error.message : 'The dataset could not be switched.',
      );
      this.failed.set(true);
    } finally {
      this.busy.set(false);
      await this.load();
    }
  }

  private async load(): Promise<void> {
    try {
      this.datasets.set(await this.admin.datasets());
    } catch {
      this.status.set('The datasets could not be loaded.');
      this.failed.set(true);
    }
  }
}
