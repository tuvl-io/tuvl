import { expect, type Page } from '@playwright/test'

/** When the tuvl dev process answering now started (dev mode reports it on /health). */
export async function started(page: Page): Promise<number> {
  const health = await page.request.get('/health')
  return ((await health.json()) as { started: number }).started
}

/**
 * Do *save*, then wait until tuvl dev has restarted with the saved file. Saving a workflow or Python restarts the
 * server, and what a test does meanwhile is lost with the old process: a breakpoint, a run started, a model list.
 */
export async function saveAndRestart(page: Page, save: () => Promise<void>): Promise<void> {
  const before = await started(page)
  await save()
  await expect.poll(() => started(page).catch(() => before), { timeout: 30_000 }).not.toBe(before)
}
