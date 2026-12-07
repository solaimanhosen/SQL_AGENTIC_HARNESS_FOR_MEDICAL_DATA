import { TestBed } from '@angular/core/testing';

import { AgentApi, ApiError } from '../api/agent-api';
import { ConversationDetail, ConversationSummary, DatasetInfo, StreamEvent } from '../api/types';
import {
  answerFixture,
  catalogFixture,
  conversationFixture,
  summaryFixture,
} from '../testing/fixtures';
import { Toasts } from '../ui/toasts';
import { ChatStore, MAX_QUESTION_CHARS } from './chat-store';

type Script = (
  question: string,
  conversationId: string | null,
  signal?: AbortSignal,
) => AsyncGenerator<StreamEvent>;

const UM_DATASET: DatasetInfo = {
  id: 'um',
  label: 'Utilization management, Q1 2024',
  description: 'Synthetic utilization reviews.',
  examples: ['What was the inpatient approval rate?'],
  as_of: '2024-03-31',
};

const SWITCHED = new ApiError(
  409,
  'inactive_dataset',
  'This conversation uses Synthea patient records, which is not the data in use now.',
);

function setup(script: Script) {
  const calls: { question: string; conversationId: string | null }[] = [];
  const api = {
    askStream: (question: string, conversationId: string | null, signal?: AbortSignal) => {
      calls.push({ question, conversationId });
      return script(question, conversationId, signal);
    },
    stopQuestion: vi.fn(async (_id: string) => undefined),
    conversations: vi.fn(async (_search?: string): Promise<ConversationSummary[]> => [
      summaryFixture(),
    ]),
    conversation: vi.fn(async (_id: string): Promise<ConversationDetail> => conversationFixture()),
    updateConversation: vi.fn(async (id: string, changes: { title?: string; pinned?: boolean }) =>
      summaryFixture({
        id,
        ...(changes.title ? { title: changes.title } : {}),
        ...(changes.pinned !== undefined
          ? { pinned_at: changes.pinned ? '2026-10-21T12:00:00Z' : null }
          : {}),
      }),
    ),
    models: vi.fn(async () => catalogFixture()),
    deleteConversation: vi.fn(async (_id: string) => undefined),
    dataset: vi.fn(async () => UM_DATASET),
  };
  TestBed.configureTestingModule({ providers: [{ provide: AgentApi, useValue: api }] });
  const store = TestBed.inject(ChatStore);
  store.wait = async () => undefined;
  return { store, calls, api };
}

const answered: Script = async function* (question, conversationId) {
  yield {
    type: 'conversation',
    conversationId: conversationId ?? 'c'.repeat(32),
    turn: conversationId ? 2 : 1,
  };
  yield { type: 'step', step: { kind: 'sql', detail: 'SELECT 1' } };
  yield { type: 'answer', answer: answerFixture({ question }) };
};

function failing(error: ApiError): Script {
  return async function* () {
    throw error;
  };
}

describe('ChatStore', () => {
  it('records the steps and the answer, then remembers the conversation', async () => {
    const { store, calls } = setup(answered);

    await store.ask('  How many have diabetes?  ');
    await store.ask('What about heart disease?');

    const [first, second] = store.exchanges();
    expect(first.question).toBe('How many have diabetes?');
    expect(first.status).toBe('answered');
    expect(first.steps).toEqual([{ kind: 'sql', detail: 'SELECT 1' }]);
    expect(first.answer?.headline).toBe('Eight patients have diabetes.');
    expect(calls.map((call) => call.conversationId)).toEqual([null, 'c'.repeat(32)]);
    expect(second.status).toBe('answered');
  });

  it('keeps a step once however many times it is reported', async () => {
    const running = { id: 2, kind: 'sql' as const, detail: 'SELECT 1', status: 'running' as const };
    const { store } = setup(async function* (question) {
      yield { type: 'conversation', conversationId: 'c'.repeat(32), turn: 1 };
      yield {
        type: 'step',
        step: { id: 1, kind: 'reasoning', detail: 'Count', status: 'running' },
      };
      yield {
        type: 'step',
        step: { id: 1, kind: 'reasoning', detail: 'Count them.', status: 'ok' },
      };
      yield { type: 'step', step: running };
      yield { type: 'step', step: { ...running, status: 'ok', row_count: 1, query_number: 1 } };
      yield { type: 'answer', answer: answerFixture({ question }) };
    });

    await store.ask('How many have diabetes?');

    expect(store.exchanges()[0].steps).toEqual([
      { id: 1, kind: 'reasoning', detail: 'Count them.', status: 'ok' },
      { id: 2, kind: 'sql', detail: 'SELECT 1', status: 'ok', row_count: 1, query_number: 1 },
    ]);
  });

  it('shows the answer as a draft while it is written, then replaces it', async () => {
    let release!: () => void;
    const { store } = setup(async function* (question) {
      yield { type: 'conversation', conversationId: 'c'.repeat(32), turn: 1 };
      yield { type: 'draft', draft: { headline: 'Eight pat', findings: [] } };
      yield { type: 'draft', draft: { headline: 'Eight patients.', findings: ['8 match'] } };
      await new Promise<void>((resolve) => (release = resolve));
      yield { type: 'answer', answer: answerFixture({ question }) };
    });

    const pending = store.ask('How many?');
    await vi.waitFor(() => expect(store.exchanges()[0].draft?.findings).toEqual(['8 match']));
    expect(store.exchanges()[0].status).toBe('working');
    release();
    await pending;
    expect(store.exchanges()[0].status).toBe('answered');
    expect(store.exchanges()[0].draft).toBeUndefined();
  });

  it('drops the draft when the question fails midway', async () => {
    const { store } = setup(async function* () {
      yield { type: 'draft', draft: { headline: 'Eight pat', findings: [] } };
      throw new ApiError(503, 'connection', 'Could not reach the Anthropic API.');
    });
    await store.ask('How many?');
    expect(store.exchanges()[0].status).toBe('failed');
    expect(store.exchanges()[0].draft).toBeUndefined();
  });

  it('starts over after a new conversation', async () => {
    const { store, calls } = setup(answered);
    await store.ask('first');
    store.newConversation();
    await store.ask('second');
    expect(store.exchanges().map((exchange) => exchange.question)).toEqual(['second']);
    expect(calls[1].conversationId).toBeNull();
  });

  it('ignores empty and oversized questions', async () => {
    const { store, calls } = setup(answered);
    await store.ask('   ');
    await store.ask('x'.repeat(MAX_QUESTION_CHARS + 1));
    expect(calls).toEqual([]);
    expect(store.exchanges()).toEqual([]);
  });

  it('marks a question refused for an ended session as failed, to ask again after signing in', async () => {
    let attempts = 0;
    const { store } = setup(async function* (question, conversationId) {
      attempts += 1;
      if (attempts === 1) {
        throw new ApiError(401, 'unauthenticated', 'Sign in to continue.');
      }
      yield* answered(question, conversationId);
    });

    await store.ask('How many?');
    expect(store.exchanges()[0].status).toBe('failed');
    await store.retry(store.lastFailed()!.id);
    expect(store.exchanges()[0].status).toBe('answered');
  });

  it('forgets a conversation the service no longer knows', async () => {
    const { store } = setup(answered);
    await store.ask('first');
    TestBed.inject(AgentApi).askStream = failing(
      new ApiError(404, 'unknown_conversation', 'Expired.'),
    );
    await store.ask('follow-up');
    expect(store.conversationId()).toBeNull();
    expect(store.exchanges()[1].error?.message).toBe('Expired.');
  });

  it('is busy while a question is being answered', async () => {
    let release!: () => void;
    const { store, calls } = setup(async function* (question, conversationId) {
      await new Promise<void>((resolve) => (release = resolve));
      yield* answered(question, conversationId);
    });

    const pending = store.ask('slow');
    expect(store.busy()).toBe(true);
    await store.ask('impatient');
    expect(calls.length).toBe(1);
    release();
    await pending;
    expect(store.busy()).toBe(false);
  });

  it('lists stored conversations, and again after each answer', async () => {
    const { store, api } = setup(answered);
    await store.refreshConversations();
    expect(store.conversations().map((item) => item.title)).toEqual([
      'How many patients have diabetes?',
    ]);
    await store.ask('first');
    await vi.waitFor(() => expect(api.conversations).toHaveBeenCalledTimes(2));
  });

  it('opens a stored conversation and continues it', async () => {
    const { store, calls, api } = setup(answered);
    const id = 'd'.repeat(32);

    expect(await store.open(id)).toBe(true);

    expect(api.conversation).toHaveBeenCalledWith(id);
    const [shown] = store.exchanges();
    expect(shown.status).toBe('answered');
    expect(shown.question).toBe('How many patients have diabetes?');
    expect(shown.steps).toEqual([{ kind: 'sql', detail: 'SELECT 1' }]);
    expect(shown.answer?.queries[0].rows).toEqual([[8]]);

    await store.ask('And heart disease?');
    expect(calls).toEqual([{ question: 'And heart disease?', conversationId: id }]);
    expect(store.exchanges().length).toBe(2);
    expect(new Set(store.exchanges().map((exchange) => exchange.id)).size).toBe(2);
  });

  it('keeps the screen as it is when a conversation cannot be opened', async () => {
    const { store, api } = setup(answered);
    await store.refreshConversations();
    await store.ask('first');
    api.conversation.mockRejectedValue(new ApiError(404, 'unknown_conversation', 'Deleted.'));

    expect(await store.open('c'.repeat(32))).toBe(false);

    expect(store.exchanges().length).toBe(1);
    expect(store.conversations()).toEqual([]);
  });

  it('renames a conversation in the list', async () => {
    const { store, api } = setup(answered);
    await store.refreshConversations();
    await store.rename('c'.repeat(32), 'Diabetes counts');
    expect(api.updateConversation).toHaveBeenCalledWith('c'.repeat(32), {
      title: 'Diabetes counts',
    });
    expect(store.conversations()[0].title).toBe('Diabetes counts');
  });

  it('starts on the default model, and accepts only choices the service offers', async () => {
    const { store } = setup(answered);
    await store.loadModels();
    expect(store.choice()).toEqual({ model: 'claude-opus-5', effort: 'high' });

    store.choose({ model: 'claude-haiku-5-5', effort: 'low' });
    expect(store.choice()).toEqual({ model: 'claude-haiku-5-5', effort: 'low' });
    store.choose({ model: 'claude-haiku-5-5', effort: 'max' }); // Haiku here offers up to high
    store.choose({ model: 'claude-fable-5-1', effort: 'high' }); // not offered at all
    expect(store.choice()).toEqual({ model: 'claude-haiku-5-5', effort: 'low' });
  });

  it('starts a new chat on the default model, after a question on another', async () => {
    const { store } = setup(answered);
    await store.loadModels();
    store.choose({ model: 'claude-haiku-5-5', effort: 'low' });
    await store.ask('How many?');
    store.newConversation();
    expect(store.choice()).toEqual({ model: 'claude-opus-5', effort: 'high' });
  });

  it('stops a question on the service, which ends the stream as stopped', async () => {
    let release!: () => void;
    const { store, api } = setup(async function* () {
      yield { type: 'conversation', conversationId: 'c'.repeat(32), turn: 1 };
      await new Promise<void>((resolve) => (release = resolve));
      throw new ApiError(409, 'stopped', 'Stopped before the answer was finished.');
    });
    const asking = store.ask('How many?');
    await vi.waitFor(() => expect(store.conversationId()).toBe('c'.repeat(32)));

    const stopping = store.stop();
    expect(store.stopping()).toBe(true);
    await stopping;
    expect(api.stopQuestion).toHaveBeenCalledWith('c'.repeat(32));
    release();
    await asking;
    expect(store.exchanges()[0].status).toBe('failed');
    expect(store.exchanges()[0].error?.kind).toBe('stopped');
    expect(store.stopping()).toBe(false);
  });

  it('closes the stream when stopped before the service has named the conversation', async () => {
    const { store, api } = setup(async function* (_q, _c, signal) {
      await new Promise<void>((_resolve, reject) =>
        signal!.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError'))),
      );
    });
    const asking = store.ask('How many?');
    await store.stop();
    await asking;
    expect(api.stopQuestion).not.toHaveBeenCalled();
    expect(store.exchanges()[0].error?.kind).toBe('stopped');
    expect(store.exchanges()[0].error?.message).toBe(
      'Stopped. Nothing was saved for this question.',
    );
  });

  it('says so in a toast when a rename cannot be saved', async () => {
    const { store, api } = setup(answered);
    await store.refreshConversations();
    api.updateConversation.mockRejectedValue(new ApiError(0, 'unreachable', 'Down.'));
    await store.rename('c'.repeat(32), 'New title');
    expect(
      TestBed.inject(Toasts)
        .items()
        .map((item) => item.message),
    ).toEqual(['The new title could not be saved.']);
  });

  it('marks the list as loaded once it has been asked for, even if that failed', async () => {
    const { store, api } = setup(answered);
    api.conversations.mockRejectedValue(new ApiError(0, 'unreachable', 'Down.'));
    expect(store.listLoaded()).toBe(false);
    await store.refreshConversations();
    expect(store.listLoaded()).toBe(true);
  });

  it('sends the choice with the question', async () => {
    const { store, api } = setup(answered);
    const asked = vi.spyOn(api, 'askStream');
    await store.loadModels();
    store.choose({ model: 'claude-haiku-5-5', effort: 'medium' });
    await store.ask('How many?');
    expect(asked).toHaveBeenCalledWith('How many?', null, expect.any(AbortSignal), {
      model: 'claude-haiku-5-5',
      effort: 'medium',
    });
  });

  it('keeps the current choice when the catalog cannot be read, so the service default applies', async () => {
    const { store, api } = setup(answered);
    api.models.mockRejectedValue(new ApiError(0, 'unreachable', 'Down.'));
    await store.loadModels();
    expect(store.catalog()).toBeNull();
    expect(store.choice()).toBeNull();
  });

  it('pins and unpins a conversation in the list and in search results', async () => {
    const { store, api } = setup(answered);
    await store.refreshConversations();
    await store.search('diabetes');
    await store.pin('c'.repeat(32), true);
    expect(api.updateConversation).toHaveBeenCalledWith('c'.repeat(32), { pinned: true });
    expect(store.conversations()[0].pinned_at).toBe('2026-10-21T12:00:00Z');
    expect(store.searchResults()![0].pinned_at).toBe('2026-10-21T12:00:00Z');

    await store.pin('c'.repeat(32), false);
    expect(store.conversations()[0].pinned_at).toBeNull();
  });

  it('searches on the service, and keeps only the newest search when answers cross', async () => {
    const { store, api } = setup(answered);
    let releaseSlow!: () => void;
    api.conversations.mockImplementation(async (text?: string) => {
      if (text === 'slow') {
        await new Promise<void>((resolve) => (releaseSlow = resolve));
        return [summaryFixture({ title: 'stale' })];
      }
      return text ? [summaryFixture({ title: 'fresh' })] : [summaryFixture()];
    });

    const slow = store.search('slow');
    await store.search('fresh');
    releaseSlow();
    await slow;
    expect(store.searchResults()!.map((item) => item.title)).toEqual(['fresh']);

    await store.search('   ');
    expect(store.searchResults()).toBeNull();
  });

  it('shows no results, not an error, when a search fails', async () => {
    const { store, api } = setup(answered);
    api.conversations.mockRejectedValue(new ApiError(0, 'unreachable', 'Down.'));
    await store.search('diabetes');
    expect(store.searchResults()).toEqual([]);
  });

  it('deletes a conversation, and clears the screen when it is the one shown', async () => {
    const { store, api } = setup(answered);
    await store.refreshConversations();
    await store.open('c'.repeat(32));

    await store.remove('c'.repeat(32));

    expect(api.deleteConversation).toHaveBeenCalledWith('c'.repeat(32));
    expect(store.conversations()).toEqual([]);
    expect(store.exchanges()).toEqual([]);
    expect(store.conversationId()).toBeNull();
  });

  it('leaves the screen alone when another conversation is deleted', async () => {
    const { store } = setup(answered);
    await store.open('c'.repeat(32));
    await store.remove('d'.repeat(32));
    expect(store.exchanges().length).toBe(1);
    expect(store.conversationId()).toBe('c'.repeat(32));
  });

  it('fetches the answer from the service when only the stream was lost', async () => {
    const { store, api } = setup(async function* () {
      yield { type: 'conversation', conversationId: 'c'.repeat(32), turn: 1 };
      yield { type: 'draft', draft: { headline: 'Eight pat', findings: [] } };
      throw new ApiError(502, 'stream_ended', 'The service stopped before sending an answer.');
    });
    api.conversation
      .mockResolvedValueOnce(conversationFixture({ busy: true, history: [] }))
      .mockResolvedValueOnce(conversationFixture());

    await store.ask('How many?');

    expect(api.conversation).toHaveBeenCalledTimes(2);
    expect(store.exchanges()[0].status).toBe('answered');
    expect(store.exchanges()[0].answer?.headline).toBe('Eight patients have diabetes.');
  });

  it('reports the lost stream when the run did not finish on the service either', async () => {
    const { store, api } = setup(async function* () {
      yield { type: 'conversation', conversationId: 'c'.repeat(32), turn: 1 };
      throw new ApiError(502, 'stream_ended', 'The service stopped before sending an answer.');
    });
    api.conversation.mockResolvedValue(conversationFixture({ busy: false, history: [] }));

    await store.ask('How many?');

    expect(store.exchanges()[0].status).toBe('failed');
    expect(store.exchanges()[0].error?.kind).toBe('stream_ended');
  });

  it('reads the dataset in use, and keeps going without it', async () => {
    const { store, api } = setup(answered);
    await store.loadDataset();
    expect(store.dataset()).toEqual(UM_DATASET);
    api.dataset.mockRejectedValue(new ApiError(0, 'unreachable', 'Down.'));
    await store.loadDataset();
    expect(store.dataset()).toEqual(UM_DATASET);
  });

  it('follows a dataset switch when a hidden conversation is opened', async () => {
    const { store, api } = setup(answered);
    await store.refreshConversations();
    api.conversation.mockRejectedValue(SWITCHED);
    api.conversations.mockResolvedValue([]);

    expect(await store.open('c'.repeat(32))).toBe(false);
    await vi.waitFor(() => expect(store.dataset()?.id).toBe('um'));

    expect(store.conversations()).toEqual([]);
    expect(api.conversations).toHaveBeenCalledTimes(2);
    expect(
      TestBed.inject(Toasts)
        .items()
        .map((item) => item.message),
    ).toEqual([SWITCHED.message]);
  });

  it('starts afresh when a follow-up meets a conversation from another dataset', async () => {
    const { store, api } = setup(answered);
    await store.ask('first');
    TestBed.inject(AgentApi).askStream = failing(SWITCHED);
    await store.ask('follow-up');
    expect(store.conversationId()).toBeNull();
    expect(store.exchanges()[1].error?.message).toBe(SWITCHED.message);
    await vi.waitFor(() => expect(api.dataset).toHaveBeenCalled());
  });
});
