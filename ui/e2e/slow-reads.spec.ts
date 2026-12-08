import { expect, test, type Page } from '@playwright/test'

/** Holds every response of `pattern` until the returned function is called. */
async function holdResponses(page: Page, pattern: string): Promise<() => void> {
  let release!: () => void
  const released = new Promise<void>((r) => { release = r })
  await page.route(pattern, async (route) => {
    await released
    await route.continue()
  })
  return release
}

// A slow server (a project check in flight on a large project) must not look like a broken file, nor leave an
// empty editor whose save would overwrite the file.
test('a workflow still loading shows that it is loading, not a YAML error', async ({ page }) => {
  const release = await holdResponses(page, '**/dev/text/workflows/*.y*ml')
  await page.goto('/insight/workflows?wf=triage_ticket')
  await expect(page.getByRole('status').filter({ hasText: /Loading triage_ticket/ })).toBeVisible()
  await expect(page.getByText('The canvas needs valid YAML')).toHaveCount(0)
  await expect(page.locator('.cm-editor')).toHaveCount(0)
  release()
  await expect(page.getByRole('status').filter({ hasText: /Loading triage_ticket/ })).toHaveCount(0)
  await expect(page.getByText('The canvas needs valid YAML')).toHaveCount(0)
})

test('the spec editor shows no editor and cannot save before the spec arrives', async ({ page }) => {
  const release = await holdResponses(page, '**/dev/text/specs/*.md')
  await page.goto('/insight/specs/edit/SPEC-SM-0001-01.md')
  await expect(page.getByRole('status')).toContainText('Loading specs/SPEC-SM-0001-01.md')
  await expect(page.locator('.cm-editor')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Save' })).toBeDisabled()
  release()
  await expect(page.locator('.cm-editor')).toBeVisible()
})

test('the specs page derives task status without running the tests', async ({ page }) => {
  const asked: string[] = []
  page.on('request', (r) => { if (r.url().includes('/dev/specs/status')) asked.push(r.url()) })
  await page.goto('/insight/specs?spec=SPEC-SM-0001-01.md')
  await expect(page.getByRole('button', { name: /SPEC-SM-0001-01/ }).first()).toBeVisible()
  await expect.poll(() => asked.length).toBeGreaterThan(0)
  expect(asked.filter((u) => u.includes('tests=true'))).toEqual([])
})
