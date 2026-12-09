import { expect, test, type Page } from '@playwright/test'
import { saveAndRestart, started } from './server'

// Saving a store reloads the dev server, so this runs with the other file-writing tests (see playwright.config.ts).
async function open(page: Page) {
  await page.goto('/insight/storage')
  await page.getByRole('button', { name: /^smoke-files/ }).click()
}

const field = (page: Page, label: string) => page.getByLabel(label, { exact: true })

test('a store is created, viewed and edited with the form, and as YAML in Advanced', async ({ page }) => {
  await page.goto('/insight/storage')
  await page.getByRole('button', { name: 'New store', exact: true }).click()
  await field(page, 'Name').fill('smoke-files')
  await field(page, 'Root directory').fill('./data/smoke-files')
  await field(page, 'Prefix').fill('first/')
  await expect(page.getByLabel('Store YAML')).toContainText('prefix: first/')
  await saveAndRestart(page, () => page.getByRole('button', { name: 'Create store' }).click())

  await open(page)
  await expect(field(page, 'Prefix')).toHaveValue('first/')
  await expect(field(page, 'Name')).toBeDisabled()

  await field(page, 'Prefix').fill('second/')
  await saveAndRestart(page, () => page.getByRole('button', { name: 'Save', exact: true }).click())
  await open(page)
  await expect(page.getByText('prefix second/')).toBeVisible()

  // the form refuses a literal key before saving; Revert brings back the saved store
  await field(page, 'Provider').selectOption('s3')
  await field(page, 'Bucket').fill('smoke')
  await field(page, 'Access key').fill('AKIA-LITERAL')
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Access key must be an ${ENV_VAR} reference, not a literal.')).toBeVisible()
  await page.getByRole('button', { name: 'Revert' }).click()
  await expect(field(page, 'Root directory')).toHaveValue('./data/smoke-files')

  // what only the engine checks is refused by the dev API, and tuvl dev keeps running
  const running = await started(page)
  await field(page, 'Max object bytes').fill('999999999')
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText(/max_object_bytes: Input should be less than or equal to/)).toBeVisible()
  expect(await started(page)).toBe(running)
  await page.getByRole('button', { name: 'Revert' }).click()

  // Advanced edits the file as text: the form follows, and the save keeps what was typed
  await page.getByRole('button', { name: 'Advanced' }).click()
  const yaml = page.getByLabel('Store YAML').locator('textarea')
  await yaml.fill((await yaml.inputValue()).replace('prefix: second/', 'prefix: third/ # typed in Advanced'))
  await expect(field(page, 'Prefix')).toHaveValue('third/')
  await saveAndRestart(page, () => page.getByRole('button', { name: 'Validate & Save' }).click())
  await open(page)
  await expect(field(page, 'Prefix')).toHaveValue('third/')
  await expect(page.getByLabel('Store YAML')).toContainText('# typed in Advanced')
})
