import { expect, test, type Page } from '@playwright/test'

const workflow = (agents: string) => `kind: Workflow
version: tuvl/v2
metadata: { name: triage_ticket, description: Half typed }
spec:
  trigger:
    http: { path: /tickets, method: POST }
  agents:
    - id: first
      engine: code
      code: { run: first }
      routes: { default: END }
${agents}`

async function open(page: Page, text: string) {
  await page.route('**/dev/text/workflows/triage_ticket.yaml', (route) =>
    route.request().method() === 'GET' ? route.fulfill({ body: text, contentType: 'text/plain' }) : route.abort())
  await page.goto('/insight/workflows?wf=triage_ticket')
}

test('a list item just begun keeps the editor, the page and the draft', async ({ page }) => {
  await open(page, workflow(''))
  await page.getByRole('button', { name: 'YAML', exact: true }).click()
  const editor = page.locator('.cm-content')
  await editor.click()
  await page.keyboard.press('ControlOrMeta+End')
  await page.keyboard.type('    - ')
  await page.getByRole('button', { name: 'Canvas', exact: true }).click()
  await expect(page.getByText(/agent 2 of spec.agents is not a mapping/)).toBeVisible()
  await page.getByRole('button', { name: 'YAML', exact: true }).click()
  await editor.click()
  await page.keyboard.press('ControlOrMeta+End')
  await page.keyboard.type('id: second')
  await page.getByRole('button', { name: 'Canvas', exact: true }).click()
  await expect(page.locator('.react-flow__node').filter({ hasText: 'second' })).toBeVisible()
})

test('an engine name half typed is drawn as unknown', async ({ page }) => {
  await open(page, workflow('    - id: second\n      engine: ll\n'))
  await expect(page.locator('.react-flow__node').filter({ hasText: 'second' })).toContainText('Unknown engine')
})

test('a canvas that cannot be drawn leaves the YAML to correct', async ({ page }) => {
  await open(page, workflow('').replace('path: /tickets', 'path: { a: 1 }'))
  await expect(page.getByText(/The canvas could not be drawn/)).toBeVisible()
  await page.getByRole('button', { name: 'Open the YAML' }).click()
  await expect(page.locator('.cm-content')).toContainText('path: { a: 1 }')
})

test('a page that fails leaves the navigation', async ({ page }) => {
  await page.route('**/api/approvals', (route) => route.fulfill({ json: { not: 'a list' } }))
  await page.goto('/insight/runs')
  await page.getByRole('button', { name: /^approvals/i }).click()
  await expect(page.getByText('This page could not be shown.')).toBeVisible()
  await page.getByRole('link', { name: 'Specs', exact: true }).click()
  await expect(page).toHaveURL(/specs$/)
  await expect(page.getByText('This page could not be shown.')).toHaveCount(0)
})

test('a list and a json field of an approval are typed by hand', async ({ page }) => {
  await page.route('**/api/approvals', (route) => route.fulfill({
    json: [{
      approval_id: 'a1', run_id: 'r1', agent_id: 'review', kind: 'human', status: 'pending', required_group: null, expires_at: null,
      title: 'Review', form: { tags: { type: 'list[str]', required: true }, extra: { type: 'json', required: true } },
    }],
  }))
  const sent: unknown[] = []
  await page.route('**/api/approvals/a1', (route) => { sent.push(route.request().postDataJSON()); return route.fulfill({ json: {} }) })
  await page.goto('/insight/runs')
  await page.getByRole('button', { name: /^approvals/i }).click()

  const tags = page.getByLabel(/^tags/)
  await tags.pressSequentially('["a"')
  await page.getByLabel(/^extra/).pressSequentially('{"k": 1}')
  await page.getByRole('button', { name: 'Submit decision' }).click()
  await expect(page.getByText(/^Not a valid list\[str\]/)).toBeVisible()
  expect(sent).toEqual([])

  await tags.press('End')
  await tags.pressSequentially(', "b"]')
  await expect(page.getByText(/^Not a valid list\[str\]/)).toHaveCount(0)
  await page.getByRole('button', { name: 'Submit decision' }).click()
  await expect.poll(() => sent).toEqual([{ values: { tags: ['a', 'b'], extra: { k: 1 } } }])
})
