import { Component, computed, input, output } from '@angular/core';
import { RouterLink } from '@angular/router';

import { AnswerView } from './answer-view';
import { Exchange } from './chat-store';
import { describeStep, queriesRun } from './steps';
import { StepsPanel } from './steps-panel';

/**
 * One question and what became of it: the steps the agent took, above everything else and
 * through every state, then the answer as a draft while it is written, then the checked
 * answer or the failure. Every string from the service is rendered through Angular interpolation,
 * which escapes it: stored data can carry injected text, and the agent is told to quote such
 * text when it reports it, so nothing here or in the views below is ever treated as HTML.
 */
@Component({
  selector: 'app-exchange-view',
  imports: [AnswerView, RouterLink, StepsPanel],
  templateUrl: './exchange-view.html',
  styleUrl: './exchange-view.css',
})
export class ExchangeView {
  readonly exchange = input.required<Exchange>();
  /** The person's "Show caveats & assumptions" setting, which the answer view explains. */
  readonly showCaveats = input(true);
  readonly retry = output<number>();

  protected readonly latestStep = computed(() => {
    const { steps, draft } = this.exchange();
    if (draft) {
      return 'Writing the answer';
    }
    return steps.length ? describeStep(steps[steps.length - 1]) : 'Reading the question';
  });
  protected readonly queriesRun = computed(() => queriesRun(this.exchange().steps));
}
