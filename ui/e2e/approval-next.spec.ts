import { expect, test } from '@playwright/test'

test('the next approval of an open run shows its own arguments', async ({ page }) => {
  const approval = (id: string, tool: string, args: object) => ({
    approval_id: id, run_id: 'r1', agent_id: 'loop', kind: 'tool', status: 'pending', required_group: null, expires_at: null, tool, args,
  })
  let waiting = approval('a', 'refund', { order: 1 })
  await page.route('**/api/runs/r1', (route) => route.fulfill({
    json: { run_id: 'r1', workflow: 'w', status: 'waiting_human', trigger: 'api', current_agent: 'loop', end: null, output: null, error: null, tokens_used: 0, created_at: null, updated_at: null, approval: waiting },
  }))
  await page.route('**/api/runs/r1/events*', (route) => route.fulfill({ contentType: 'text/event-stream', body: '' }))
  await page.goto('/insight/runs?run=r1')
  const args = page.getByLabel('Tool arguments')
  await expect(args).toHaveValue(/"order": 1/)
  await page.getByLabel('Message to the agent').fill('for the first one')

  waiting = approval('b', 'close_ticket', { ticket: 7 })
  await expect(page.getByText('close_ticket')).toBeVisible({ timeout: 10_000 })
  await expect(args).toHaveValue(JSON.stringify({ ticket: 7 }, null, 2))
  await expect(page.getByLabel('Message to the agent')).toHaveValue('')
  await expect(page.getByRole('button', { name: 'Approve', exact: true })).toBeVisible()
})
