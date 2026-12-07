import { Injectable, computed, inject, signal } from '@angular/core';

import { AgentApi, ApiError } from '../api/agent-api';
import { Toasts } from '../ui/toasts';
import { mergeStep } from './steps';
import {
  Answer,
  ConversationChanges,
  ConversationSummary,
  DatasetInfo,
  Draft,
  ModelCatalog,
  ModelChoice,
  Step,
} from '../api/types';

export const MAX_QUESTION_CHARS = 2000;

/** How often, and how many times, a run whose stream was lost is looked for on the service. */
export const RECOVER_EVERY_MS = 2000;
export const RECOVER_ATTEMPTS = 60;

/** One question and what became of it. */
export interface Exchange {
  id: number;
  question: string;
  status: 'working' | 'answered' | 'failed';
  steps: Step[];
  /** The answer so far, while it is still being written. Gone once the answer arrives. */
  draft?: Draft;
  answer?: Answer;
  error?: ApiError;
}

/**
 * The conversation on screen and the list of stored ones. Each question after the first
 * carries the conversation id, so the service can read it as a follow-up. The service keeps
 * every conversation, so one can be opened again and continued. It lists only the conversations
 * of the dataset an admin has made active.
 */
@Injectable({ providedIn: 'root' })
export class ChatStore {
  private readonly api = inject(AgentApi);
  private readonly toasts = inject(Toasts);
  /** Ends the stream of the question being answered, if Stop is pressed before it has an id. */
  private abort: AbortController | null = null;
  private nextId = 1;

  readonly exchanges = signal<Exchange[]>([]);
  readonly conversationId = signal<string | null>(null);
  /** Stored conversations, most recently used first. */
  readonly conversations = signal<ConversationSummary[]>([]);
  /** False until the list has been asked for once, so the sidebar can show placeholders. */
  readonly listLoaded = signal(false);
  /** True while a stored conversation is being fetched. */
  readonly opening = signal(false);
  /** True from pressing Stop until the question has ended. */
  readonly stopping = signal(false);
  /** Conversations matching the search text, or null when nothing is being searched. */
  readonly searchResults = signal<ConversationSummary[] | null>(null);
  /** Counts searches, so an answer to an older one never replaces a newer one's. */
  private searchCount = 0;
  /** Replaceable in tests, so recovering a lost stream does not wait on a real clock. */
  wait = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
  readonly busy = computed(() =>
    this.exchanges().some((exchange) => exchange.status === 'working'),
  );
  /** The models on offer. Null until the service has said, when its default applies. */
  readonly catalog = signal<ModelCatalog | null>(null);
  /** The model and effort the next question runs on. It may change between questions. */
  readonly choice = signal<ModelChoice | null>(null);
  /** The dataset questions are answered from. Null until the service has said. */
  readonly dataset = signal<DatasetInfo | null>(null);

  /** Ask which dataset is in use. Without an answer the page keeps its general wording. */
  async loadDataset(): Promise<void> {
    try {
      this.dataset.set(await this.api.dataset());
    } catch {
      // Kept as it was; an ended session sends the person to sign in (Auth).
    }
  }

  /** An admin switched datasets since this page loaded: follow the one now in use. */
  private datasetSwitched(): void {
    void this.loadDataset();
    void this.refreshConversations();
  }

  /**
   * Fetch the models on offer, and start with the default if nothing is chosen yet, or with
   * `reset`, after the person changed their default.
   */
  async loadModels({ reset = false }: { reset?: boolean } = {}): Promise<void> {
    try {
      const catalog = await this.api.models();
      this.catalog.set(catalog);
      if (reset || !this.choice()) {
        this.useDefault();
      }
    } catch {
      // Without the list the picker stays hidden and the service's default applies. An
      // ended session is handled where every request reports it (Auth).
    }
  }

  /** Change the model or effort. Only a combination the service offers is accepted. */
  choose(choice: ModelChoice): void {
    if (offers(this.catalog(), choice)) {
      this.choice.set(choice);
    }
  }

  async ask(question: string): Promise<void> {
    question = question.trim();
    if (!question || question.length > MAX_QUESTION_CHARS || this.busy()) {
      return;
    }
    const id = this.nextId++;
    this.exchanges.update((list) => [...list, { id, question, status: 'working', steps: [] }]);
    await this.run(id, question);
  }

  /** Ask a failed question again, for example after the access token was entered. */
  async retry(id: number): Promise<void> {
    const exchange = this.exchanges().find((item) => item.id === id);
    if (!exchange || exchange.status !== 'failed' || this.busy()) {
      return;
    }
    this.patch(id, { status: 'working', steps: [], draft: undefined, error: undefined });
    await this.run(id, exchange.question);
  }

  /** Forget the conversation, so the next question starts fresh, on the person's default model. */
  newConversation(): void {
    if (this.busy()) {
      return;
    }
    this.exchanges.set([]);
    this.conversationId.set(null);
    this.useDefault();
  }

  /** The service's default for this person: their own default model, or the service's. */
  private useDefault(): void {
    const catalog = this.catalog();
    if (catalog) {
      this.choice.set({ model: catalog.default_model, effort: catalog.default_effort });
    }
  }

  /** Fetch the list of stored conversations. A failure leaves the list as it was. */
  async refreshConversations(): Promise<void> {
    try {
      this.conversations.set(await this.api.conversations());
    } catch {
      // Kept as it was; an ended session sends the person to sign in (Auth).
    } finally {
      this.listLoaded.set(true);
    }
  }

  /** Show a stored conversation, so it can be read and continued. False if it could not be. */
  async open(id: string): Promise<boolean> {
    if (this.busy()) {
      return false;
    }
    this.opening.set(true);
    try {
      const stored = await this.api.conversation(id);
      this.exchanges.set(
        stored.history.map((turn) => ({
          id: this.nextId++,
          question: turn.question,
          status: 'answered',
          steps: turn.steps,
          answer: turn.answer,
        })),
      );
      this.conversationId.set(id);
      // Continue on the model and effort its latest answer used, if they are still offered.
      if (stored.last_model && stored.last_effort) {
        this.choose({ model: stored.last_model, effort: stored.last_effort });
      }
      return true;
    } catch (error) {
      if (error instanceof ApiError && error.kind === 'unknown_conversation') {
        this.conversations.update((list) => list.filter((item) => item.id !== id));
        this.toasts.error('That conversation was deleted or never existed.');
      } else if (error instanceof ApiError && error.kind === 'inactive_dataset') {
        // Kept by the service, and listed again once its dataset is back in use.
        this.conversations.update((list) => list.filter((item) => item.id !== id));
        this.toasts.error(error.message);
        this.datasetSwitched();
      } else if (!(error instanceof ApiError && error.status === 401)) {
        this.toasts.error('The conversation could not be opened. Try again.');
      }
      return false;
    } finally {
      this.opening.set(false);
    }
  }

  async rename(id: string, title: string): Promise<void> {
    await this.update(id, { title });
  }

  /** Pin a conversation to the top of the list, or unpin it. */
  async pin(id: string, pinned: boolean): Promise<void> {
    await this.update(id, { pinned });
  }

  private async update(id: string, changes: ConversationChanges): Promise<void> {
    try {
      this.replace(await this.api.updateConversation(id, changes));
    } catch {
      this.toasts.error(
        changes.title !== undefined
          ? 'The new title could not be saved.'
          : 'The pin could not be changed.',
      );
      await this.refreshConversations();
    }
  }

  /** Put a changed conversation into the list, and into the search results if it is there. */
  private replace(summary: ConversationSummary): void {
    const swap = (list: ConversationSummary[]) =>
      list.map((item) => (item.id === summary.id ? summary : item));
    this.conversations.update(swap);
    this.searchResults.update((found) => found && swap(found));
  }

  /**
   * Search titles and questions on the service. Empty text ends the search. A failed search
   * shows no results rather than an error, since the full list is still there.
   */
  async search(text: string): Promise<void> {
    const count = ++this.searchCount;
    if (!text.trim()) {
      this.searchResults.set(null);
      return;
    }
    try {
      const found = await this.api.conversations(text);
      if (count === this.searchCount) {
        this.searchResults.set(found);
      }
    } catch (error) {
      if (count === this.searchCount) {
        this.searchResults.set([]);
      }
    }
  }

  /** Delete a stored conversation. If it is the one on screen, the screen starts fresh. */
  async remove(id: string): Promise<void> {
    if (this.busy() && id === this.conversationId()) {
      return;
    }
    try {
      await this.api.deleteConversation(id);
    } catch (error) {
      if (!(error instanceof ApiError) || error.kind !== 'unknown_conversation') {
        this.toasts.error(
          error instanceof ApiError && error.kind === 'busy'
            ? 'That conversation is still answering. Delete it when it has finished.'
            : 'The conversation could not be deleted.',
        );
        await this.refreshConversations();
        return;
      }
    }
    this.conversations.update((list) => list.filter((item) => item.id !== id));
    this.searchResults.update((found) => found && found.filter((item) => item.id !== id));
    if (id === this.conversationId()) {
      this.exchanges.set([]);
      this.conversationId.set(null);
    }
  }

  lastFailed(): Exchange | undefined {
    return [...this.exchanges()].reverse().find((exchange) => exchange.status === 'failed');
  }

  private async run(id: number, question: string): Promise<void> {
    let turn: number | null = null;
    this.abort = new AbortController();
    try {
      const stream = this.api.askStream(
        question,
        this.conversationId(),
        this.abort.signal,
        this.choice(),
      );
      for await (const event of stream) {
        if (event.type === 'conversation') {
          this.conversationId.set(event.conversationId);
          turn = event.turn;
        } else if (event.type === 'step') {
          this.patch(id, (exchange) => ({ steps: mergeStep(exchange.steps, event.step) }));
        } else if (event.type === 'draft') {
          this.patch(id, { draft: event.draft });
        } else {
          this.patch(id, { status: 'answered', answer: event.answer, draft: undefined });
        }
      }
      void this.refreshConversations();
    } catch (error) {
      const failure =
        error instanceof ApiError
          ? error
          : error instanceof DOMException && error.name === 'AbortError'
            ? new ApiError(0, 'stopped', 'Stopped. Nothing was saved for this question.')
            : new ApiError(0, 'error', 'Something went wrong in the page.');
      if (failure.kind === 'stream_ended' && turn !== null) {
        // Only the connection was lost. The service finishes the run and stores it.
        const answer = await this.recover(this.conversationId()!, turn);
        if (answer) {
          this.patch(id, { status: 'answered', answer, draft: undefined });
          void this.refreshConversations();
          return;
        }
      }
      if (failure.kind === 'unknown_conversation') {
        // The service restarted or forgot the conversation. The next question starts anew.
        this.conversationId.set(null);
      } else if (failure.kind === 'inactive_dataset') {
        // The conversation's dataset is no longer in use. Asking again starts one on the new data.
        this.conversationId.set(null);
        this.datasetSwitched();
      }
      this.patch(id, { status: 'failed', error: failure, draft: undefined });
    } finally {
      this.abort = null;
      this.stopping.set(false);
    }
  }

  /**
   * Stop the question being answered. The service ends the run at its next step and saves
   * nothing for it. Before the conversation has an id, the stream is simply closed.
   */
  async stop(): Promise<void> {
    if (!this.busy() || this.stopping()) {
      return;
    }
    this.stopping.set(true);
    const id = this.conversationId();
    if (id) {
      try {
        await this.api.stopQuestion(id);
        return; // the stream ends with a "stopped" error event
      } catch {
        // Fall through: at least stop following it here.
      }
    }
    this.abort?.abort();
  }

  /** Wait for a run whose stream was lost to finish on the service, and fetch its answer. */
  private async recover(conversationId: string, turn: number): Promise<Answer | null> {
    try {
      for (let attempt = 0; attempt < RECOVER_ATTEMPTS; attempt++) {
        const stored = await this.api.conversation(conversationId);
        const found = stored.history.find((item) => item.turn === turn);
        if (found || !stored.busy) {
          return found?.answer ?? null;
        }
        await this.wait(RECOVER_EVERY_MS);
      }
    } catch {
      // The service cannot be reached either, so the failure is shown as it is.
    }
    return null;
  }

  private patch(
    id: number,
    change: Partial<Exchange> | ((exchange: Exchange) => Partial<Exchange>),
  ): void {
    this.exchanges.update((list) =>
      list.map((exchange) =>
        exchange.id === id
          ? { ...exchange, ...(typeof change === 'function' ? change(exchange) : change) }
          : exchange,
      ),
    );
  }
}

/** Whether the catalog offers this model at this effort. */
function offers(catalog: ModelCatalog | null, choice: ModelChoice): boolean {
  const model = catalog?.models.find((item) => item.id === choice.model);
  return !!model && model.efforts.includes(choice.effort);
}
