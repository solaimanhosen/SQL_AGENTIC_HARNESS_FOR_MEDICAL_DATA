import { signal } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { Router } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';

import { AgentApi, ApiError, UNREACHABLE } from '../api/agent-api';
import { ConversationSummary, DatasetInfo, Health, StreamEvent } from '../api/types';
import { provideAppRouter } from '../app.config';
import { Auth } from '../auth/auth';
import {
  answerFixture,
  catalogFixture,
  conversationFixture,
  summaryFixture,
  userFixture,
} from '../testing/fixtures';
import { ChatPage, EXAMPLE_QUESTIONS } from './chat-page';

const HEALTH: Health = {
  status: 'ok',
  database: true,
  tables: 18,
  model: 'claude-opus-5',
  as_of: '2026-08-16',
};

function fakeApi(
  stream: () => AsyncGenerator<StreamEvent>,
  health: () => Promise<Health> = async () => HEALTH,
  dataset?: () => Promise<DatasetInfo>,
) {
  return {
    dataset: vi.fn(
      dataset ??
        (async () => {
          throw new ApiError(404, 'not_found', 'A service from before datasets.');
        }),
    ),
    signedOut: signal(0),
    me: vi.fn(async () => userFixture()),
    authConfig: vi.fn(async () => ({ registration_open: true, google_enabled: false })),
    logout: vi.fn(async () => undefined),
    stopQuestion: vi.fn(async (_id: string) => undefined),
    health: vi.fn(health),
    askStream: vi.fn(stream),
    conversations: vi.fn(async (_search?: string): Promise<ConversationSummary[]> => []),
    conversation: vi.fn(async (_id: string) => conversationFixture()),
    updateConversation: vi.fn(async (id: string, changes: { title?: string; pinned?: boolean }) =>
      summaryFixture({
        id,
        title:
          changes.title ??
          (id === 'c'.repeat(32)
            ? 'How many patients have diabetes?'
            : '<b>Heart</b> disease by age'),
        pinned_at: changes.pinned ? '2026-10-21T12:00:00Z' : null,
      }),
    ),
    deleteConversation: vi.fn(async (_id: string) => undefined),
    models: vi.fn(async () => catalogFixture()),
  };
}

/** Open the app at an address, as a page load would, and return the chat page. */
async function render(api: ReturnType<typeof fakeApi>, url = '/') {
  TestBed.configureTestingModule({
    providers: [{ provide: AgentApi, useValue: api }, provideAppRouter()],
  });
  const harness = await RouterTestingHarness.create();
  await harness.navigateByUrl(url, ChatPage);
  const fixture = harness.fixture;
  await fixture.whenStable();
  const element = harness.routeNativeElement as HTMLElement;
  return { fixture, element, harness };
}

/** The address the router is showing. */
function address(): string {
  return TestBed.inject(Router).url;
}

async function* answers(overrides = {}): AsyncGenerator<StreamEvent> {
  yield { type: 'conversation', conversationId: 'c'.repeat(32), turn: 1 };
  yield { type: 'answer', answer: answerFixture(overrides) };
}

describe('ChatPage', () => {
  it('shows the service status and the example questions', async () => {
    const { element } = await render(fakeApi(answers));
    expect(element.querySelector('.status')?.textContent).toContain(
      'Connected · synthetic data as of 2026-08-16',
    );
    const examples = [...element.querySelectorAll('.example')].map((button) =>
      button.textContent?.trim(),
    );
    expect(examples).toEqual(EXAMPLE_QUESTIONS);
  });

  it('introduces the dataset in use, with its own example questions', async () => {
    const um: DatasetInfo = {
      id: 'um',
      label: 'Utilization management, Q1 2024',
      description: 'Synthetic utilization reviews for the first quarter of 2024.',
      examples: ['What was the inpatient approval rate?', 'What was the 30-day readmission rate?'],
      as_of: '2024-03-31',
    };
    const { element } = await render(
      fakeApi(
        answers,
        async () => ({ ...HEALTH, dataset: 'um', dataset_label: um.label, as_of: um.as_of }),
        async () => um,
      ),
    );
    expect(element.querySelector('.status')?.textContent).toContain(
      'Connected · Utilization management, Q1 2024, as of 2024-03-31',
    );
    expect(element.querySelector('.intro .dataset')?.textContent?.trim()).toBe(um.description);
    const examples = [...element.querySelectorAll('.example')].map((button) =>
      button.textContent?.trim(),
    );
    expect(examples).toEqual(um.examples);
  });

  it('says plainly when the service cannot be reached, without developer commands', async () => {
    const { element } = await render(
      fakeApi(answers, async () => {
        throw new ApiError(0, 'unreachable', UNREACHABLE);
      }),
    );
    const status = element.querySelector('.status');
    expect(status?.textContent).toContain('The service cannot be reached');
    expect(status?.textContent).not.toContain('sql_agent');
    expect(status?.classList).toContain('down');
  });

  it('asks an example question and shows the answer with its citations', async () => {
    const api = fakeApi(answers);
    const { fixture, element } = await render(api);

    (element.querySelector('.example') as HTMLButtonElement).click();
    await fixture.whenStable();

    expect(api.askStream).toHaveBeenCalledWith(
      EXAMPLE_QUESTIONS[0],
      null,
      expect.any(AbortSignal),
      {
        model: 'claude-opus-5',
        effort: 'high',
      },
    );
    expect(element.querySelector('.question')?.textContent).toBe(EXAMPLE_QUESTIONS[0]);
    expect(element.querySelector('.headline')?.textContent).toBe('Eight patients have diabetes.');
    expect(element.querySelector('.findings li')?.textContent).toContain('Query 1');
    expect(element.querySelector('.caveats')?.textContent).toContain('Small cohort.');
    expect(element.querySelector('.meta')?.textContent).toContain('1 query');
  });

  it('leaves caveats out of the answer for a person who has them switched off', async () => {
    const api = fakeApi(answers);
    api.me.mockResolvedValue(userFixture({ show_caveats: false }));
    const { fixture, element } = await render(api);

    (element.querySelector('.example') as HTMLButtonElement).click();
    await fixture.whenStable();

    expect(element.querySelector('.headline')?.textContent).toBe('Eight patients have diabetes.');
    expect(element.querySelector('.caveats')).toBeNull();
    expect(element.querySelector('.definitions')).toBeNull();
    expect(element.querySelector('app-query-list')).toBeNull();
    expect(element.querySelector('main')?.textContent).not.toContain('Small cohort.');
    expect(element.querySelector('.findings .cite')?.textContent?.trim()).toBe('Query 1');

    // Switched on in Settings, the answer already on the page shows them, with nothing asked again.
    TestBed.inject(Auth).user.set(userFixture({ show_caveats: true }));
    await fixture.whenStable();
    expect(element.querySelector('.caveats')?.textContent).toContain('Small cohort.');
    expect(element.querySelector('.definitions')).not.toBeNull();
    expect(element.querySelector('app-query-list')).not.toBeNull();
    expect(api.askStream).toHaveBeenCalledTimes(1);
  });

  it('renders text from the data as text, never as HTML', async () => {
    const injected = '<img src=x onerror="alert(1)"> <b>bold</b>';
    const { fixture, element } = await render(
      fakeApi(() =>
        answers({ headline: injected, findings: [{ statement: injected, query_numbers: [1] }] }),
      ),
    );
    (element.querySelector('.example') as HTMLButtonElement).click();
    await fixture.whenStable();

    expect(element.querySelector('.headline')?.textContent).toBe(injected);
    expect(element.querySelector('.exchange img')).toBeNull();
    expect(element.querySelector('.exchange b')).toBeNull();
  });

  it('shows the draft as plain text while the answer is written', async () => {
    const injected = '<img src=x onerror="alert(1)">Eight pat';
    let release!: () => void;
    const api = fakeApi(async function* () {
      yield { type: 'conversation', conversationId: 'c'.repeat(32), turn: 1 };
      yield { type: 'draft', draft: { headline: injected, findings: ['8 match'] } };
      await new Promise<void>((resolve) => (release = resolve));
      yield { type: 'answer', answer: answerFixture() };
    });
    const { fixture, element } = await render(api);

    (element.querySelector('.example') as HTMLButtonElement).click();
    await vi.waitFor(async () => {
      await fixture.whenStable();
      expect(element.querySelector('.draft-headline')?.textContent).toBe(injected);
    });
    expect(element.querySelector('.draft-findings li')?.textContent).toBe('8 match');
    expect(element.querySelector('.now')?.textContent).toContain('Writing the answer');
    expect(element.querySelector('.exchange img')).toBeNull();
    expect(element.querySelector('.headline')).toBeNull();

    release();
    await vi.waitFor(async () => {
      await fixture.whenStable();
      expect(element.querySelector('.headline')?.textContent).toBe('Eight patients have diabetes.');
    });
    expect(element.querySelector('.draft')).toBeNull();
  });

  it('sends you to sign in when the session has ended, and back here afterwards', async () => {
    const api = fakeApi(async function* () {
      // What the real client does when the service answers 401.
      api.signedOut.update((count) => count + 1);
      throw new ApiError(401, 'unauthenticated', 'Sign in to continue.');
    });
    const { fixture, element } = await render(api, '/c/' + 'c'.repeat(32));
    await vi.waitFor(async () => {
      await fixture.whenStable();
      expect(element.querySelector('.headline')).not.toBeNull();
    });

    (element.querySelector('textarea') as HTMLTextAreaElement).value = 'And now?';
    element.querySelector('textarea')!.dispatchEvent(new Event('input'));
    await fixture.whenStable();
    element
      .querySelector('textarea')!
      .dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }));
    await vi.waitFor(async () => {
      await fixture.whenStable();
      expect(address()).toBe('/login?next=%2Fc%2F' + 'c'.repeat(32));
    });
  });

  it('turns the send button into Stop while an answer is written, and stops it', async () => {
    let release!: () => void;
    const api = fakeApi(async function* () {
      yield { type: 'conversation', conversationId: 'c'.repeat(32), turn: 1 };
      await new Promise<void>((resolve) => (release = resolve));
      throw new ApiError(
        409,
        'stopped',
        'Stopped before the answer was finished. Nothing was saved for this question.',
      );
    });
    const { fixture, element } = await render(api);
    (element.querySelector('.example') as HTMLButtonElement).click();
    await vi.waitFor(async () => {
      await fixture.whenStable();
      expect(element.querySelector('button.stop')).not.toBeNull();
    });
    (element.querySelector('button.stop') as HTMLButtonElement).click();
    await fixture.whenStable();
    expect(api.stopQuestion).toHaveBeenCalledWith('c'.repeat(32));
    release();
    await vi.waitFor(async () => {
      await fixture.whenStable();
      expect(element.querySelector('.failed.stopped p')?.textContent).toContain(
        'Nothing was saved',
      );
    });
    expect(element.querySelector('.failed.stopped button')?.textContent?.trim()).toBe('Ask again');
    expect(element.querySelector('button.stop')).toBeNull();
    expect(element.querySelector('.thread [aria-live]')?.textContent).toContain('Stopped');
  });

  it('announces an answer when it arrives', async () => {
    const { fixture, element } = await render(fakeApi(answers));
    (element.querySelector('.example') as HTMLButtonElement).click();
    await fixture.whenStable();
    expect(element.querySelector('.thread [aria-live]')?.textContent).toBe(
      'Answer ready: Eight patients have diabetes.',
    );
    expect(element.querySelector('h2.question')?.textContent).toBe(EXAMPLE_QUESTIONS[0]);
  });

  it('shows placeholders, not "no conversations", until the list has loaded', async () => {
    let release!: () => void;
    const api = fakeApi(answers);
    api.conversations.mockImplementation(
      () => new Promise((resolve) => (release = () => resolve([summaryFixture()]))),
    );
    const { fixture, element } = await render(api);
    expect(element.querySelectorAll('.side .placeholders .skeleton').length).toBe(5);
    expect(element.querySelector('.side .empty')).toBeNull();
    release();
    await vi.waitFor(async () => {
      await fixture.whenStable();
      expect(element.querySelector('.side .placeholders')).toBeNull();
    });
  });

  it('grows the question box with its text, up to a limit', async () => {
    const { fixture, element } = await render(fakeApi(answers));
    const box = element.querySelector('textarea') as HTMLTextAreaElement;
    Object.defineProperty(box, 'scrollHeight', { configurable: true, get: () => 500 });
    box.value = 'line\n'.repeat(30);
    box.dispatchEvent(new Event('input'));
    await fixture.whenStable();
    expect(box.style.height).toBe('192px');
    expect(box.style.overflowY).toBe('auto');
  });

  /** Open the profile menu at the foot of the sidebar and return its items by their text. */
  async function profileItems(fixture: ComponentFixture<unknown>, element: HTMLElement) {
    (element.querySelector('.side .account app-profile-menu button') as HTMLButtonElement).click();
    await fixture.whenStable();
    const items = [...document.querySelectorAll<HTMLButtonElement>('.profile .menu-item')];
    return new Map(items.map((item) => [item.textContent?.trim() ?? '', item]));
  }

  it('shows who is signed in at the foot of the sidebar, not in the header', async () => {
    const { fixture, element } = await render(fakeApi(answers));
    expect(element.querySelector('.bar app-profile-menu')).toBeNull();
    const entry = element.querySelector(
      '.side .account app-profile-menu button',
    ) as HTMLButtonElement;
    expect(entry.querySelector('.avatar')?.textContent?.trim()).toBe('AL');
    expect(entry.querySelector('.who-name')?.textContent?.trim()).toBe('Ann Lee');
    expect(entry.getAttribute('aria-label')).toBe('Account: Ann Lee');
    // It is the last thing in the sidebar, after the conversation list.
    expect(element.querySelector('.side')?.lastElementChild?.classList.contains('account')).toBe(
      true,
    );

    const items = await profileItems(fixture, element);
    expect(document.querySelector('.profile .email')?.textContent).toBe('ann@example.org');
    expect([...items.keys()]).toEqual(['Settings', 'Usage', 'Log out']);
  });

  it('offers the admin console in the profile menu to admins only', async () => {
    const api = fakeApi(answers);
    api.me.mockResolvedValue(userFixture({ role: 'admin' }));
    const { fixture, element } = await render(api);
    const items = await profileItems(fixture, element);
    expect([...items.keys()]).toEqual(['Settings', 'Usage', 'Admin', 'Log out']);
    expect(document.querySelector('.profile .role')?.textContent?.trim()).toBe('Administrator');
  });

  it.each([
    ['Settings', '/account?tab=preferences'],
    ['Usage', '/account?tab=usage'],
  ])('opens %s from the profile menu', async (label, url) => {
    const { fixture, element } = await render(fakeApi(answers));
    (await profileItems(fixture, element)).get(label)!.click();
    await vi.waitFor(async () => {
      await fixture.whenStable();
      expect(address()).toBe(url);
    });
  });

  it('closes a menu in the phone drawer with Escape, and the drawer only with the next', async () => {
    // At phone width the sidebar is a drawer. The test browser has no matchMedia of its own.
    const view = window as { matchMedia?: unknown };
    view.matchMedia = () => ({ matches: true });
    try {
      const { fixture, element } = await render(fakeApi(answers));
      (element.querySelector('.menu-toggle') as HTMLButtonElement).click();
      await fixture.whenStable();
      const drawer = element.querySelector('.side')!;
      expect(drawer.classList.contains('open')).toBe(true);

      const items = await profileItems(fixture, element);
      // The menu handles the key itself, which marks it as dealt with. It reads the key's
      // code, as the CDK does.
      const escape = { key: 'Escape', keyCode: 27, bubbles: true, cancelable: true };
      items.get('Settings')!.dispatchEvent(new KeyboardEvent('keydown', escape));
      await fixture.whenStable();
      expect(document.querySelector('.profile.menu')).toBeNull();
      expect(drawer.classList.contains('open')).toBe(true);

      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      await fixture.whenStable();
      expect(drawer.classList.contains('open')).toBe(false);
    } finally {
      delete view.matchMedia;
    }
  });

  it('logs out from the profile menu', async () => {
    const api = fakeApi(answers);
    const { fixture, element } = await render(api);
    (await profileItems(fixture, element)).get('Log out')!.click();
    await vi.waitFor(async () => {
      await fixture.whenStable();
      expect(address()).toBe('/login');
    });
    expect(api.logout).toHaveBeenCalled();
  });

  it('sends a typed question with Enter and clears the box', async () => {
    const api = fakeApi(answers);
    const { fixture, element } = await render(api);
    const box = element.querySelector('textarea') as HTMLTextAreaElement;

    box.value = 'How many patients are there?';
    box.dispatchEvent(new Event('input'));
    await fixture.whenStable();
    box.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }));
    await fixture.whenStable();

    expect(api.askStream).toHaveBeenCalledWith(
      'How many patients are there?',
      null,
      expect.any(AbortSignal),
      {
        model: 'claude-opus-5',
        effort: 'high',
      },
    );
    expect(box.value).toBe('');
  });

  describe('choosing the model', () => {
    /** Open one of the picker's menus and pick the item whose name is this. */
    async function pick(fixture: ComponentFixture<unknown>, menu: number, name: string) {
      const pills = fixture.nativeElement.querySelectorAll('app-model-picker .pill');
      (pills[menu] as HTMLButtonElement).click();
      await fixture.whenStable();
      const items = [...document.querySelectorAll<HTMLButtonElement>('.picker-menu .menu-item')];
      items.find((item) => item.querySelector('.name')?.textContent?.trim() === name)!.click();
      await fixture.whenStable();
    }
    const pills = (element: HTMLElement) =>
      [...element.querySelectorAll('app-model-picker .pill')].map((pill) =>
        pill.textContent?.trim(),
      );

    it('starts on the default and lists every model with its price and evaluation', async () => {
      const { fixture, element } = await render(fakeApi(answers));
      expect(pills(element)).toEqual(['Opus 5', 'High effort']);

      (element.querySelector('app-model-picker .pill') as HTMLButtonElement).click();
      await fixture.whenStable();
      const options = [...document.querySelectorAll('.picker-menu .option')];
      expect(options.map((option) => option.querySelector('.name')?.textContent?.trim())).toEqual([
        'Opus 5',
        'Haiku 5.5',
      ]);
      expect(options[1].querySelector('.facts')?.textContent).toContain(
        '$0.10 / $0.50 per million tokens',
      );
      expect(options[1].querySelector('.facts')?.textContent).toContain('Not yet evaluated');
      expect(options[0].getAttribute('aria-checked')).toBe('true');
    });

    it('asks on the model and effort picked, keeping an effort the new model offers', async () => {
      const api = fakeApi(answers);
      const { fixture, element } = await render(api);

      await pick(fixture, 1, 'Low');
      await pick(fixture, 0, 'Haiku 5.5');
      expect(pills(element)).toEqual(['Haiku 5.5', 'Low effort']);

      (element.querySelector('.example') as HTMLButtonElement).click();
      await fixture.whenStable();
      expect(api.askStream).toHaveBeenLastCalledWith(
        EXAMPLE_QUESTIONS[0],
        null,
        expect.any(AbortSignal),
        {
          model: 'claude-haiku-5-5',
          effort: 'low',
        },
      );
    });

    it("takes the new model's default when it does not offer the effort", async () => {
      const { fixture, element } = await render(fakeApi(answers));
      await pick(fixture, 1, 'Max');
      await pick(fixture, 0, 'Haiku 5.5');
      expect(pills(element)).toEqual(['Haiku 5.5', 'Medium effort']);
    });

    it('continues a reopened conversation on the model its latest answer used', async () => {
      const api = fakeApi(answers);
      api.conversation.mockResolvedValue(
        conversationFixture({ last_model: 'claude-haiku-5-5', last_effort: 'low' }),
      );
      const { fixture, element } = await render(api, '/c/' + 'c'.repeat(32));
      await vi.waitFor(async () => {
        await fixture.whenStable();
        expect(pills(element)).toEqual(['Haiku 5.5', 'Low effort']);
      });
    });

    it('shows the model and effort under each answer', async () => {
      const { fixture, element } = await render(
        fakeApi(() => answers({ model: 'claude-haiku-5-5', effort: 'low' })),
      );
      (element.querySelector('.example') as HTMLButtonElement).click();
      await fixture.whenStable();
      expect(element.querySelector('.meta')?.textContent).toContain(
        'claude-haiku-5-5 at low effort',
      );
    });
  });

  describe('with stored conversations', () => {
    const other = summaryFixture({ id: 'd'.repeat(32), title: '<b>Heart</b> disease by age' });

    async function withList(url = '/') {
      const api = fakeApi(answers);
      api.conversations.mockResolvedValue([summaryFixture(), other]);
      const rendered = await render(api, url);
      const titles = () => [
        ...rendered.element.querySelectorAll<HTMLButtonElement>('.side .title'),
      ];
      return { api, titles, ...rendered };
    }

    it('lists them as plain text and opens the one that is clicked', async () => {
      const { api, titles, fixture, element } = await withList();
      expect(titles().map((button) => button.textContent?.trim())).toEqual([
        'How many patients have diabetes?',
        '<b>Heart</b> disease by age',
      ]);
      expect(element.querySelector('.side b')).toBeNull();

      titles()[0].click();
      await fixture.whenStable();

      expect(api.conversation).toHaveBeenCalledWith('c'.repeat(32));
      expect(element.querySelector('.question')?.textContent).toBe(
        'How many patients have diabetes?',
      );
      expect(element.querySelector('.headline')?.textContent).toBe('Eight patients have diabetes.');
      expect(titles()[0].getAttribute('aria-current')).toBe('true');
      expect(address()).toBe('/c/' + 'c'.repeat(32));
      expect(element.querySelector('h1')?.textContent).toBe('How many patients have diabetes?');
    });

    it('returns to the conversation named in the address after a reload', async () => {
      const { api, fixture, element } = await withList('/c/' + 'c'.repeat(32));
      await vi.waitFor(async () => {
        await fixture.whenStable();
        expect(element.querySelector('.headline')?.textContent).toBe(
          'Eight patients have diabetes.',
        );
      });
      expect(api.conversation).toHaveBeenCalledWith('c'.repeat(32));
    });

    it('moves a link from before the router, with the id after "#", to the new address', async () => {
      const { api, fixture } = await withList('/#' + 'c'.repeat(32));
      await vi.waitFor(async () => {
        await fixture.whenStable();
        expect(address()).toBe('/c/' + 'c'.repeat(32));
      });
      expect(api.conversation).toHaveBeenCalledTimes(1);
    });

    it('starts a new chat, clearing the screen and the address', async () => {
      const { fixture, element } = await withList('/c/' + 'c'.repeat(32));
      await vi.waitFor(async () => {
        await fixture.whenStable();
        expect(element.querySelector('.question')).not.toBeNull();
      });

      (element.querySelector('.side .new') as HTMLButtonElement).click();
      await vi.waitFor(async () => {
        await fixture.whenStable();
        expect(address()).toBe('/');
      });

      expect(element.querySelector('.question')).toBeNull();
      expect(element.querySelector('.intro')).not.toBeNull();
    });

    it('goes back to the address of a conversation that does not exist', async () => {
      const api = fakeApi(answers);
      api.conversation.mockRejectedValue(
        new ApiError(404, 'unknown_conversation', 'No such conversation.'),
      );
      const { fixture, element } = await render(api, '/c/' + 'e'.repeat(32));
      await vi.waitFor(async () => {
        await fixture.whenStable();
        expect(address()).toBe('/');
      });
      expect(element.querySelector('.intro')).not.toBeNull();
    });

    it('puts a new chat in the address once the service gives it an id', async () => {
      const { fixture, element } = await render(fakeApi(answers));
      (element.querySelector('.example') as HTMLButtonElement).click();
      await vi.waitFor(async () => {
        await fixture.whenStable();
        expect(address()).toBe('/c/' + 'c'.repeat(32));
      });
      expect(element.querySelector('.headline')?.textContent).toBe('Eight patients have diabetes.');
    });

    /** Open a row's "⋯" menu and pick the item with this text. */
    async function choose(fixture: ComponentFixture<unknown>, row: Element, item: string) {
      (row.querySelector('.more') as HTMLButtonElement).click();
      await fixture.whenStable();
      const items = [...document.querySelectorAll<HTMLButtonElement>('.menu .menu-item')];
      const found = items.find((button) => button.textContent?.trim() === item);
      expect(found, `menu item ${item}`).toBeDefined();
      found!.click();
      await fixture.whenStable();
    }

    it('renames a conversation from its menu', async () => {
      const { api, titles, fixture, element } = await withList();
      const row = element.querySelectorAll('.side li')[1];

      await choose(fixture, row, 'Rename');
      const input = row.querySelector('input') as HTMLInputElement;
      expect(input.value).toBe(other.title);
      input.value = 'Heart disease';
      input.dispatchEvent(new Event('input'));
      (row.querySelector('form') as HTMLFormElement).dispatchEvent(new Event('submit'));
      await fixture.whenStable();

      expect(api.updateConversation).toHaveBeenCalledWith(other.id, { title: 'Heart disease' });
      expect(api.updateConversation).toHaveBeenCalledTimes(1);
      expect(titles()[1].textContent?.trim()).toBe('Heart disease');
    });

    it('cancels a rename with Escape, keeping the old title', async () => {
      const { api, fixture, element } = await withList();
      const row = element.querySelectorAll('.side li')[1];
      await choose(fixture, row, 'Rename');
      const input = row.querySelector('input') as HTMLInputElement;
      input.value = 'Something else';
      input.dispatchEvent(new Event('input'));
      input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
      input.dispatchEvent(new Event('blur'));
      await fixture.whenStable();
      expect(api.updateConversation).not.toHaveBeenCalled();
      expect(row.querySelector('input')).toBeNull();
    });

    it('deletes a conversation only after the dialog is confirmed', async () => {
      const { api, titles, fixture, element } = await withList();
      const row = element.querySelectorAll('.side li')[1];

      await choose(fixture, row, 'Delete');
      const dialog = document.querySelector('app-confirm-dialog') as HTMLElement;
      expect(dialog.querySelector('h2')?.textContent).toBe('Delete this conversation?');
      expect(dialog.querySelector('p')?.textContent).toContain('"<b>Heart</b> disease by age"');
      expect(dialog.querySelector('b')).toBeNull();
      expect(api.deleteConversation).not.toHaveBeenCalled();

      (dialog.querySelector('.secondary') as HTMLButtonElement).click();
      await fixture.whenStable();
      expect(api.deleteConversation).not.toHaveBeenCalled();

      await choose(fixture, row, 'Delete');
      (document.querySelector('app-confirm-dialog .confirm') as HTMLButtonElement).click();
      await vi.waitFor(async () => {
        await fixture.whenStable();
        expect(api.deleteConversation).toHaveBeenCalledWith(other.id);
      });
      expect(titles().length).toBe(1);
    });

    it('pins a conversation into the Pinned section and unpins it back', async () => {
      const { api, fixture, element } = await withList();
      const sectionTitles = () =>
        [...element.querySelectorAll('.side .section .section-toggle')].map((button) =>
          button.textContent?.trim(),
        );
      expect(sectionTitles()).toEqual(['Recents']);

      await choose(fixture, element.querySelectorAll('.side li')[1], 'Pin');
      expect(api.updateConversation).toHaveBeenCalledWith(other.id, { pinned: true });
      expect(sectionTitles()).toEqual(['Pinned', 'Recents']);
      const pinnedRow = element.querySelector('#section-pinned li') as HTMLElement;
      expect(pinnedRow.querySelector('.title')?.textContent?.trim()).toBe(other.title);

      await choose(fixture, pinnedRow, 'Unpin');
      expect(api.updateConversation).toHaveBeenLastCalledWith(other.id, { pinned: false });
      expect(sectionTitles()).toEqual(['Recents']);
    });

    it('collapses a section and remembers it', async () => {
      localStorage.removeItem('sql-agent.sections');
      const { fixture, element } = await withList();
      const toggle = element.querySelector('.side .section-toggle') as HTMLButtonElement;
      expect(toggle.getAttribute('aria-expanded')).toBe('true');
      toggle.click();
      await fixture.whenStable();
      expect(toggle.getAttribute('aria-expanded')).toBe('false');
      expect((element.querySelector('#section-recents') as HTMLElement).hidden).toBe(true);
      expect(JSON.parse(localStorage.getItem('sql-agent.sections')!).recents).toBe(false);
      localStorage.removeItem('sql-agent.sections');
    });

    it('searches titles and questions on the service and shows only the matches', async () => {
      const { api, fixture, element } = await withList();
      api.conversations.mockResolvedValue([other]);
      const box = element.querySelector('#conversation-search') as HTMLInputElement;

      box.value = 'heart';
      box.dispatchEvent(new Event('input'));
      await vi.waitFor(async () => {
        await fixture.whenStable();
        expect(api.conversations).toHaveBeenLastCalledWith('heart');
        expect(element.querySelectorAll('.side li').length).toBe(1);
      });
      expect(element.querySelector('.side .label')?.textContent).toBe('Results');

      api.conversations.mockResolvedValue([]);
      box.value = 'cancer';
      box.dispatchEvent(new Event('input'));
      await vi.waitFor(async () => {
        await fixture.whenStable();
        expect(element.querySelector('.side .empty')?.textContent).toBe(
          'No conversations match "cancer".',
        );
      });

      box.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
      await fixture.whenStable();
      expect(box.value).toBe('');
      expect(element.querySelectorAll('.side li').length).toBe(2);
    });

    it('puts the cursor in the search box on Ctrl+K, opening the sidebar if it was a rail', async () => {
      localStorage.setItem('sql-agent.sidebar', JSON.stringify({ width: 272, collapsed: true }));
      const { fixture, element } = await withList();
      expect(element.querySelector('#conversation-search')).toBeNull();

      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true }));
      await fixture.whenStable();
      expect(document.activeElement?.id).toBe('conversation-search');
      expect(element.classList).not.toContain('collapsed');
      localStorage.removeItem('sql-agent.sidebar');
    });
  });

  describe('sidebar size', () => {
    beforeEach(() => localStorage.removeItem('sql-agent.sidebar'));
    afterEach(() => localStorage.removeItem('sql-agent.sidebar'));

    const host = (element: HTMLElement) => element as HTMLElement;
    const width = (element: HTMLElement) => host(element).style.getPropertyValue('--side-width');

    it('collapses and expands without touching the conversation', async () => {
      const api = fakeApi(answers);
      const { fixture, element } = await render(api);
      (element.querySelector('.example') as HTMLButtonElement).click();
      await fixture.whenStable();

      const toggle = () => element.querySelector('.side .toggle') as HTMLButtonElement;
      expect(toggle().getAttribute('aria-label')).toBe('Hide conversations');
      toggle().click();
      await fixture.whenStable();
      expect(element.classList).toContain('collapsed');
      expect(JSON.parse(localStorage.getItem('sql-agent.sidebar')!).collapsed).toBe(true);
      expect(element.querySelector('.headline')?.textContent).toBe('Eight patients have diabetes.');

      // The rail keeps the toggle first, with New chat and Search, and no list.
      expect(toggle().getAttribute('aria-label')).toBe('Show conversations');
      expect(element.querySelector('.side .rail-actions')).not.toBeNull();
      expect(element.querySelector('.side nav')).toBeNull();
      expect(element.querySelector('.side')?.firstElementChild?.firstElementChild).toBe(toggle());
      // The person's entry stays at the foot of the rail, as the avatar alone.
      const entry = element.querySelector('.side .account app-profile-menu button')!;
      expect(entry.classList.contains('avatar-button')).toBe(true);
      expect(entry.querySelector('.avatar')?.textContent?.trim()).toBe('AL');
      expect(element.querySelector('.side .who-name')).toBeNull();
      expect(entry.getAttribute('aria-label')).toBe('Account: Ann Lee');

      toggle().click();
      await fixture.whenStable();
      expect(element.classList).not.toContain('collapsed');
      expect(element.querySelector('.headline')?.textContent).toBe('Eight patients have diabetes.');
      expect(api.askStream).toHaveBeenCalledTimes(1);
      expect(api.conversation).not.toHaveBeenCalled();
    });

    it('is resized by dragging its edge, within limits, and remembers the width', async () => {
      const { fixture, element } = await render(fakeApi(answers));
      const edge = element.querySelector('.resizer') as HTMLElement;
      expect(width(element)).toBe('272px');

      edge.dispatchEvent(new MouseEvent('pointerdown', { button: 0, clientX: 272 }));
      edge.dispatchEvent(new MouseEvent('pointermove', { clientX: 350 }));
      await fixture.whenStable();
      expect(element.classList).toContain('resizing');
      expect(width(element)).toBe('350px');

      edge.dispatchEvent(new MouseEvent('pointermove', { clientX: 20 }));
      edge.dispatchEvent(new MouseEvent('pointerup'));
      await fixture.whenStable();
      expect(element.classList).not.toContain('resizing');
      expect(width(element)).toBe('200px');
      expect(edge.getAttribute('aria-valuenow')).toBe('200');

      edge.dispatchEvent(new MouseEvent('pointermove', { clientX: 400 }));
      await fixture.whenStable();
      expect(width(element)).toBe('200px');
      expect(JSON.parse(localStorage.getItem('sql-agent.sidebar')!).width).toBe(200);
    });

    it('is resized with the keyboard and reset with a double-click', async () => {
      const { fixture, element } = await render(fakeApi(answers));
      const edge = element.querySelector('.resizer') as HTMLElement;

      edge.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }));
      edge.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }));
      await fixture.whenStable();
      expect(width(element)).toBe('304px');

      edge.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home' }));
      await fixture.whenStable();
      expect(width(element)).toBe('200px');

      edge.dispatchEvent(new MouseEvent('dblclick'));
      await fixture.whenStable();
      expect(width(element)).toBe('272px');
    });

    it('opens at the size and state it was left in', async () => {
      localStorage.setItem('sql-agent.sidebar', JSON.stringify({ width: 330, collapsed: true }));
      const { element } = await render(fakeApi(answers));
      expect(width(element)).toBe('330px');
      expect(element.classList).toContain('collapsed');
    });
  });
});
