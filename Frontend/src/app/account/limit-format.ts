import { LimitPeriod, LimitUnit, UsageLimit, UsageStanding } from '../api/types';

const NUMBER = new Intl.NumberFormat('en-US');
const MONEY = new Intl.NumberFormat('en-US', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const DAY = new Intl.DateTimeFormat('en-GB', {
  day: 'numeric',
  month: 'long',
  year: 'numeric',
  timeZone: 'UTC',
});

export const UNIT_LABELS: Record<LimitUnit, string> = { usd: 'US dollars', tokens: 'Tokens' };
export const PERIOD_LABELS: Record<LimitPeriod, string> = {
  day: 'Day',
  week: 'Week',
  month: 'Month',
};

/** The smallest and largest amount a limit may be, as the service checks them. */
export const LIMIT_RANGE: Record<LimitUnit, { min: number; max: number }> = {
  usd: { min: 0.01, max: 100_000 },
  tokens: { min: 1_000, max: 10_000_000_000 },
};

/** "$4.20" or "12,500 tokens". A small dollar amount keeps enough places to be read. */
export function amountText(amount: number, unit: LimitUnit): string {
  if (unit === 'tokens') {
    return NUMBER.format(Math.round(amount)) + ' tokens';
  }
  return '$' + (amount > 0 && amount < 0.01 ? amount.toFixed(4) : MONEY.format(amount));
}

/** "$5.00 per month" or "1,000,000 tokens per day". */
export function limitText(limit: UsageLimit): string {
  return amountText(limit.amount, limit.unit) + ' per ' + limit.period;
}

/** "1 January 2027 at 00:00 UTC": a limit resets when its calendar period ends, in UTC. */
export function resetText(resetsAt: string): string {
  return DAY.format(new Date(resetsAt)) + ' at 00:00 UTC';
}

/** How much of the limit is used, from 0 to 100. */
export function usedShare(standing: UsageStanding): number {
  return Math.max(0, Math.min(100, (100 * standing.used) / standing.limit.amount));
}

/** Why an amount cannot be a limit, or null if it can. */
export function limitProblem(unit: LimitUnit, amount: number): string | null {
  const { min, max } = LIMIT_RANGE[unit];
  if (!Number.isFinite(amount)) {
    return 'Enter an amount.';
  }
  if (unit === 'tokens' && !Number.isInteger(amount)) {
    return 'A limit in tokens is a whole number.';
  }
  if (amount < min || amount > max) {
    return unit === 'usd'
      ? 'A limit in US dollars is between $' + min.toFixed(2) + ' and $' + NUMBER.format(max) + '.'
      : 'A limit in tokens is between ' + NUMBER.format(min) + ' and ' + NUMBER.format(max) + '.';
  }
  return null;
}
