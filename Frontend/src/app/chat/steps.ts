import { Step } from '../api/types';

/** A step as a short phrase for someone waiting on an answer. */
export function describeStep(step: Step): string {
  switch (step.kind) {
    case 'turn':
      return step.detail || 'Working';
    case 'reasoning':
      return 'Thinking it through';
    case 'note':
      return 'Planning the next step';
    case 'sql':
      if (step.status === 'ok') {
        return step.query_number ? `Ran query ${step.query_number}` : 'Ran a query';
      }
      return step.status === 'error'
        ? 'A query failed, so the agent is correcting it'
        : 'Running a query';
    case 'sql_result':
      return `Query finished: ${step.detail}`;
    case 'sql_error':
      return 'A query failed, so the agent is correcting it';
    case 'analysis':
      if (step.status === 'running') {
        return `Running a ${step.tool ?? step.detail} analysis`;
      }
      return step.status === 'error'
        ? 'An analysis failed, so the agent is correcting it'
        : `Computed a ${step.detail}`;
    case 'describe_table':
      return `Reading how ${step.detail} is structured`;
    case 'lookup_definition':
      return `Looking up the definition of ${step.detail}`;
    default:
      return 'Working';
  }
}

/** How many queries have finished so far, analyses included. */
export function queriesRun(steps: Step[]): number {
  return steps.filter((step) => {
    if (step.kind === 'sql_result') {
      return true;
    }
    if (step.kind === 'sql') {
      return step.status === 'ok';
    }
    // Before a step carried its outcome, an analysis was only reported once it had worked.
    return step.kind === 'analysis' && (step.status === undefined || step.status === 'ok');
  }).length;
}

/**
 * The steps with one more report added. A step that is already there, by its id, is
 * replaced where it stands. One with no id is from before steps had them, and is added.
 */
export function mergeStep(steps: Step[], step: Step): Step[] {
  const at = step.id === undefined ? -1 : steps.findIndex((known) => known.id === step.id);
  return at < 0 ? [...steps, step] : steps.map((known, index) => (index === at ? step : known));
}

/** "8 rows in 3 ms", as a result is summed up under its statement. */
export function describeResult(step: Step): string {
  if (step.row_count === undefined) {
    return '';
  }
  const rows = `${step.row_count} ${step.row_count === 1 ? 'row' : 'rows'}`;
  const timed =
    step.elapsed_ms === undefined ? rows : `${rows} in ${Math.round(step.elapsed_ms)} ms`;
  return step.truncated ? `${timed}. More matched than were returned` : timed;
}
