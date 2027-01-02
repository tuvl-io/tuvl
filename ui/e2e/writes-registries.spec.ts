import { expect, test, type Page } from '@playwright/test'

const entry = (page: Page, name: string) => page.locator('aside nav button').filter({ hasText: name })
const link = (page: Page, name: string) => page.getByRole('link', { name, exact: true })
const save = (page: Page) => page.getByRole('button', { name: 'Save', exact: true })

async function collections(page: Page): Promise<string[]> {
  const key = await page.evaluate(() => document.querySelector('meta[name="tuvl-dev-key"]')?.getAttribute('content'))
  const res = await page.request.get('/dev/files/models/collections.yaml', { headers: { authorization: `Bearer ${key}` } })
  return ((await res.json()) as { spec: { collections: { name: string }[] } }).spec.collections.map((c) => c.name)
}

/** Serve models/embeddings.yaml from *content*; the bodies saved to it are returned, answered with *status*. */
async function embeddingsFile(page: Page, content: unknown, status = 200): Promise<unknown[]> {
  const saved: unknown[] = []
  await page.route('**/dev/files/models/embeddings.yaml', async (route) => {
    if (route.request().method() === 'GET') return route.fulfill({ json: content })
    saved.push(route.request().postDataJSON())
    return route.fulfill({ status, json: status === 200 ? { saved: 'x' } : { detail: 'disk full' } })
  })
  return saved
}

const registry = {
  kind: 'EmbeddingRegistry',
  spec: {
    embeddings: [
      { name: 'gateway-embed', model: 'litellm_proxy/embed-alias', dimensions: 1024 },
      { name: 'small', provider: 'openai', model: 'openai/text-embedding-3-small', dimensions: 1536 },
    ],
  },
}

test('a collection added on a second visit keeps the others', async ({ page }) => {
  await page.goto('/insight/collections')
  await expect(entry(page, 'kb')).toBeVisible()
  await link(page, 'Embeddings').click()
  await expect(page).toHaveURL(/embeddings$/)
  await link(page, 'Collections').click()
  await expect(entry(page, 'kb')).toBeVisible()

  await page.getByRole('button', { name: 'New collection', exact: true }).click()
  await page.getByPlaceholder('knowledge-base').fill('second-visit')
  await save(page).click()
  await expect(entry(page, 'second-visit')).toBeVisible({ timeout: 20_000 })
  await expect(entry(page, 'kb')).toBeVisible()
  await expect.poll(() => collections(page).catch(() => []), { timeout: 20_000 }).toEqual(['kb', 'second-visit'])

  await entry(page, 'second-visit').click()
  await page.getByRole('button', { name: 'Delete', exact: true }).click()
  await expect(entry(page, 'second-visit')).toHaveCount(0, { timeout: 20_000 })
  await expect.poll(() => collections(page).catch(() => []), { timeout: 20_000 }).toEqual(['kb'])
})

test('an embedding added on a second visit keeps the others, with or without a provider', async ({ page }) => {
  const saved = await embeddingsFile(page, registry)
  await page.goto('/insight/embeddings')
  await expect(entry(page, 'gateway-embed')).toBeVisible()
  await link(page, 'Collections').click()
  await expect(page).toHaveURL(/collections$/)
  await link(page, 'Embeddings').click()
  await expect(entry(page, 'small')).toBeVisible()

  await page.getByRole('button', { name: 'New embedding', exact: true }).click()
  await page.getByPlaceholder('text-embedding-3-small', { exact: true }).fill('third')
  await save(page).click()
  await expect(page.getByText('Saved', { exact: true })).toBeVisible()
  expect(saved).toHaveLength(1)
  const list = (saved[0] as typeof registry).spec.embeddings
  expect(list.slice(0, 2)).toEqual(registry.spec.embeddings)
  expect(list[2].name).toBe('third')
})

test('a save that failed says why and does not say Saved', async ({ page }) => {
  await embeddingsFile(page, registry, 500)
  await page.goto('/insight/embeddings')
  await entry(page, 'small').click()
  await save(page).click()
  await expect(page.getByText('Not saved: disk full')).toBeVisible()
  await expect(page.getByText('Saved', { exact: true })).toHaveCount(0)
})

test('a file that cannot be read shows the error and is not written', async ({ page }) => {
  await page.route('**/dev/files/models/embeddings.yaml', (route) =>
    route.fulfill({ status: 422, json: { detail: 'YAML parse error: line 3' } }))
  await page.goto('/insight/embeddings')
  await expect(page.getByText(/YAML parse error: line 3/)).toBeVisible()
  await expect(page.getByText('No embeddings defined')).toHaveCount(0)
  await page.getByRole('button', { name: 'New embedding', exact: true }).click()
  await expect(save(page)).toBeDisabled()
})
