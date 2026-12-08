import type { QueryClient } from '@tanstack/react-query'

/** The last part of the key of a query that runs the project's offline tests (minutes on a large project). */
export const WITH_TESTS = 'with-tests'
export const NO_TESTS = 'no-tests'

/** How long a project-wide check (status, drift, spec check, validation) is reused before a remount asks again. */
export const PROJECT_CHECK_STALE_MS = 30_000

/**
 * Refresh everything under `['dev']` after a change. A query that runs the tests is only marked stale: running
 * them again is the person's choice (the Run tests buttons), never a side effect of a save.
 */
export function refreshDev(qc: QueryClient): Promise<unknown> {
  return Promise.all([
    qc.invalidateQueries({ queryKey: ['dev'], predicate: (q) => !q.queryKey.includes(WITH_TESTS) }),
    qc.invalidateQueries({ queryKey: ['dev'], predicate: (q) => q.queryKey.includes(WITH_TESTS), refetchType: 'none' }),
  ])
}
