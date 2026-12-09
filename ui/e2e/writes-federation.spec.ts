import { expect, test } from '@playwright/test'
import { saveAndRestart } from './server'

// Each provider type asks for its own settings; a tuvl provider is saved, read back and edited as YAML. It is
// saved disabled, so this server's own sign-in stays as it was.
test('federation: a form per provider type, and a tuvl provider saved and edited', async ({ page }) => {
  test.setTimeout(90_000) // three saves, and each restarts the server
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(e.message))
  const name = `central_${Date.now().toString(36)}`
  const yaml = page.getByRole('complementary', { name: 'Provider YAML' })
  const type = page.getByLabel('Provider type')
  const nameField = page.getByLabel('Name', { exact: true })
  const clientId = page.getByLabel('Client ID', { exact: true })
  const save = page.getByRole('button', { name: 'Save', exact: true })

  await page.goto('/insight/federation')
  await page.getByRole('button', { name: 'Add provider' }).click()
  await expect(type).toHaveValue('google')
  await expect(nameField).toHaveValue('google')
  await expect(clientId).toHaveAttribute('placeholder', '${GOOGLE_CLIENT_ID}')

  // another type takes its own name and leaves the scope to its built-in value
  await type.selectOption('github')
  await expect(nameField).toHaveValue('github')
  await expect(clientId).toHaveAttribute('placeholder', '${GITHUB_CLIENT_ID}')
  await expect(page.getByLabel('Scope', { exact: true })).toHaveValue('')
  await expect(page.getByLabel('Scope', { exact: true })).toHaveAttribute('placeholder', 'read:user user:email')

  // a custom provider has no built-in addresses
  await type.selectOption('custom')
  await clientId.fill('${SSO_CLIENT_ID}')
  await page.getByLabel('Client secret', { exact: true }).fill('${SSO_CLIENT_SECRET}')
  await save.click()
  await expect(page.getByText('Authorization URL is required for a custom provider.')).toBeVisible()

  // the central IAM: its own fields, none of Google's
  await type.selectOption('tuvl')
  await expect(nameField).toHaveValue('central')
  await expect(clientId).toHaveAttribute('placeholder', 'hr')
  await expect(page.getByLabel('Client secret', { exact: true })).toHaveAttribute('placeholder', '${CENTRAL_CLIENT_SECRET}')
  await expect(page.getByLabel('Scope', { exact: true })).toHaveCount(0)
  await expect(page.getByLabel('Default role')).toBeDisabled()
  await nameField.fill(name)
  await page.getByLabel('Issuer').fill('${CENTRAL_IAM}')
  await clientId.fill('hr')
  await page.getByLabel('Client secret', { exact: true }).fill('${CENTRAL_CLIENT_SECRET}')
  await page.getByLabel('Publish roles').selectOption('on')
  await page.getByLabel('Local sign-in').selectOption('admins')
  await page.getByRole('switch', { name: 'Enabled' }).click()
  await expect(yaml).toContainText('provider: tuvl')
  await expect(yaml).toContainText('local_login: admins')
  await expect(yaml).not.toContainText('scope')
  await saveAndRestart(page, () => save.click())

  // read back: the values, the stored secret masked, the type fixed
  await expect(page.getByRole('button', { name: new RegExp(`${name} tuvl central IAM`) })).toBeVisible()
  await expect(page.getByLabel('Issuer')).toHaveValue('${CENTRAL_IAM}')
  await expect(page.getByLabel('Client secret', { exact: true })).toHaveValue('***')
  await expect(page.getByLabel('Publish roles')).toHaveValue('on')
  await expect(type).toBeDisabled()

  // Advanced: the form follows the YAML, and what a tuvl provider does not use is left out
  await yaml.getByRole('button', { name: 'Advanced' }).click()
  const editor = yaml.locator('textarea')
  await editor.fill((await editor.inputValue()).replace('local_login: admins', 'local_login: all\n  scope: openid'))
  await expect(page.getByLabel('Local sign-in')).toHaveValue('all')
  await expect(page.getByText('Not used by tuvl central IAM, so left out when you save: spec.scope.')).toBeVisible()
  await saveAndRestart(page, () => yaml.getByRole('button', { name: 'Validate & Save' }).click())
  await expect(page.getByLabel('Local sign-in')).toHaveValue('all')
  await expect(yaml).toContainText('local_login: all')
  await expect(yaml).not.toContainText('scope')

  page.once('dialog', (dialog) => dialog.accept())
  await saveAndRestart(page, () => page.getByRole('button', { name: 'Delete' }).click())
  await expect(page.getByRole('button', { name: new RegExp(name) })).toHaveCount(0)
  expect(errors).toEqual([])
})
