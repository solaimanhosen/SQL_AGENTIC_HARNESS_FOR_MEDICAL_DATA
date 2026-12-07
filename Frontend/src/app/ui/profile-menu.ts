import { CdkMenu, CdkMenuItem, CdkMenuTrigger } from '@angular/cdk/menu';
import { ConnectedPosition } from '@angular/cdk/overlay';
import { Component, computed, inject, input } from '@angular/core';
import { Router } from '@angular/router';
import {
  LucideChartColumn,
  LucideChevronsUpDown,
  LucideLogOut,
  LucideSettings,
  LucideShieldCheck,
} from '@lucide/angular';

import { Auth } from '../auth/auth';

/** Up to two letters for the avatar: from the name, or the email when there is no name. */
export function initials(name: string, email: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  if (words.length) {
    return (words[0][0] + (words.length > 1 ? words[words.length - 1][0] : '')).toUpperCase();
  }
  return (email[0] ?? '?').toUpperCase();
}

/** How the entry is drawn: the avatar alone, or the avatar with the person's name beside it. */
export type ProfileVariant = 'avatar' | 'row';
/** Where the menu opens from the entry. `below` is the usual place under a header button. */
export type ProfilePlacement = 'below' | 'above' | 'beside';

// Each lists the wanted place first, then where to go if that would leave the screen.
const PLACEMENTS: Record<ProfilePlacement, ConnectedPosition[]> = {
  below: [
    { originX: 'end', originY: 'bottom', overlayX: 'end', overlayY: 'top', offsetY: 4 },
    { originX: 'start', originY: 'bottom', overlayX: 'start', overlayY: 'top', offsetY: 4 },
  ],
  // From the foot of the sidebar: upwards, its left edge on the entry's.
  above: [
    { originX: 'start', originY: 'top', overlayX: 'start', overlayY: 'bottom', offsetY: -4 },
    { originX: 'start', originY: 'bottom', overlayX: 'start', overlayY: 'top', offsetY: 4 },
  ],
  // From the foot of the narrow rail: to its right, growing upwards.
  beside: [
    { originX: 'end', originY: 'bottom', overlayX: 'start', overlayY: 'bottom', offsetX: 4 },
    { originX: 'start', originY: 'top', overlayX: 'start', overlayY: 'bottom', offsetY: -4 },
  ],
};

/**
 * The signed-in person's entry, opening a menu with who they are, Settings, Usage, the
 * admin console for admins, and Log out. In the chat it sits at the foot of the sidebar,
 * as a row with their name or as the avatar alone on the rail. The account and admin pages
 * have no sidebar, so there it is the avatar in the header.
 */
@Component({
  selector: 'app-profile-menu',
  imports: [
    CdkMenu,
    CdkMenuItem,
    CdkMenuTrigger,
    LucideChartColumn,
    LucideChevronsUpDown,
    LucideLogOut,
    LucideSettings,
    LucideShieldCheck,
  ],
  template: `
    @if (auth.user(); as user) {
      @if (variant() === 'row') {
        <button
          type="button"
          class="ghost profile-row"
          [cdkMenuTriggerFor]="menu"
          [cdkMenuPosition]="positions()"
          [attr.aria-label]="'Account: ' + (user.name || user.email)"
          [title]="user.email"
        >
          <span class="avatar" aria-hidden="true">{{ letters() }}</span>
          <span class="who-name">{{ user.name || user.email }}</span>
          <svg lucideChevronsUpDown class="chevrons" [size]="14" aria-hidden="true"></svg>
        </button>
      } @else {
        <button
          type="button"
          class="ghost icon avatar-button"
          [cdkMenuTriggerFor]="menu"
          [cdkMenuPosition]="positions()"
          [attr.aria-label]="'Account: ' + (user.name || user.email)"
          [title]="user.email"
        >
          <span class="avatar" aria-hidden="true">{{ letters() }}</span>
        </button>
      }
      <ng-template #menu>
        <div class="menu profile" cdkMenu>
          <div class="who">
            <p class="name">{{ user.name || user.email }}</p>
            @if (user.name) {
              <p class="email">{{ user.email }}</p>
            }
            @if (user.role === 'admin') {
              <p class="role">
                <svg lucideShieldCheck [size]="12"></svg>
                <span>Administrator</span>
              </p>
            }
          </div>
          <div class="menu-separator" role="separator"></div>
          <button
            type="button"
            class="menu-item"
            cdkMenuItem
            (cdkMenuItemTriggered)="openAccount('preferences')"
          >
            <svg lucideSettings [size]="16"></svg>
            <span>Settings</span>
          </button>
          <button
            type="button"
            class="menu-item"
            cdkMenuItem
            (cdkMenuItemTriggered)="openAccount('usage')"
          >
            <svg lucideChartColumn [size]="16"></svg>
            <span>Usage</span>
          </button>
          @if (user.role === 'admin') {
            <button
              type="button"
              class="menu-item"
              cdkMenuItem
              (cdkMenuItemTriggered)="openAdmin()"
            >
              <svg lucideShieldCheck [size]="16"></svg>
              <span>Admin</span>
            </button>
          }
          <div class="menu-separator" role="separator"></div>
          <button
            type="button"
            class="menu-item"
            cdkMenuItem
            (cdkMenuItemTriggered)="auth.logout()"
          >
            <svg lucideLogOut [size]="16"></svg>
            <span>Log out</span>
          </button>
        </div>
      </ng-template>
    }
  `,
  styles: `
    :host {
      display: block;
      min-width: 0;
    }
    .avatar-button {
      border-radius: var(--radius-full);
    }
    .avatar {
      display: grid;
      flex: none;
      place-items: center;
      width: 1.75rem;
      height: 1.75rem;
      border-radius: var(--radius-full);
      background: var(--accent-soft);
      color: var(--accent);
      font-size: var(--text-xs);
      font-weight: var(--weight-semibold);
    }
    /* The whole width of the sidebar's foot: avatar, name, and a mark that it opens. */
    .profile-row {
      justify-content: flex-start;
      gap: var(--space-2);
      width: 100%;
      min-width: 0;
      padding: var(--space-1) var(--space-2);
      color: var(--text);
      font-weight: var(--weight-medium);
      text-align: left;
    }
    .who-name {
      flex: 1;
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .chevrons {
      flex: none;
      color: var(--text-subtle);
    }
    .profile {
      min-width: 14rem;
    }
    .who {
      padding: var(--space-2);
    }
    .who p {
      margin: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .name {
      font-weight: var(--weight-medium);
    }
    .email {
      color: var(--text-muted);
      font-size: var(--text-xs);
    }
    .role {
      display: flex;
      align-items: center;
      gap: var(--space-1);
      margin-top: var(--space-1) !important;
      color: var(--accent);
      font-size: var(--text-xs);
    }
  `,
})
export class ProfileMenu {
  protected readonly auth = inject(Auth);
  private readonly router = inject(Router);

  readonly variant = input<ProfileVariant>('avatar');
  readonly placement = input<ProfilePlacement>('below');

  protected readonly positions = computed(() => PLACEMENTS[this.placement()]);
  protected readonly letters = computed(() => {
    const user = this.auth.user();
    return user ? initials(user.name, user.email) : '';
  });

  /** Settings is the account page's Preferences, and Usage its Usage section. */
  protected openAccount(tab: 'preferences' | 'usage'): void {
    void this.router.navigate(['/account'], { queryParams: { tab } });
  }

  protected openAdmin(): void {
    void this.router.navigate(['/admin']);
  }
}
