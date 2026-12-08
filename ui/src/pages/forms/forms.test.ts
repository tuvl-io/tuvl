import { describe, expect, it } from 'vitest'
import { keepUnshown } from '../../lib/keepUnshown'
import type { FederationProviderConfig } from '../../types'
import { configToForm as federationForm, formToConfig } from './federation'

describe('keepUnshown', () => {
  it('sets and removes the shown paths and keeps the rest', () => {
    const base = { a: 1, m: { x: 1, y: 2 }, keep: [1] }
    const out = keepUnshown(base, { a: 2, m: { x: 3 } }, ['a', 'm.x', 'm.y', 'n.z'])
    expect(out).toEqual({ a: 2, m: { x: 3 }, keep: [1] })
    expect(base.m.y).toBe(2)
  })

  it('returns the built document for a new file', () => {
    expect(keepUnshown(undefined, { a: 1 }, ['b'])).toEqual({ a: 1 })
  })
})

describe('federation form', () => {
  const every: FederationProviderConfig = {
    kind: 'FederationProvider', version: 'v1', enabled: true,
    metadata: { name: 'github', description: 'Staff sign-in' },
    spec: {
      provider: 'github', client_id: '${GH_ID}', client_secret: '***', scope: 'read:user',
      auth_url: 'https://a', token_url: 'https://t', userinfo_url: 'https://u', tenant_id: 't',
      allowed_domains: ['example.com'], allowed_users: ['alice', 'bob'], default_role: 'staff', pkce: true,
      issuer: 'https://id.example', publish_roles: true, sync_roles: ['staff'], local_login: false,
    },
  }

  it('round-trips every key the server reads', () => {
    expect(formToConfig(federationForm(every))).toEqual(every)
  })

  it('changes the edited field and keeps who may sign in', () => {
    const saved = formToConfig({ ...federationForm(every), description: 'edited', enabled: false })
    expect(saved.metadata.description).toBe('edited')
    expect(saved.enabled).toBe(false)
    expect(saved.spec.allowed_users).toEqual(['alice', 'bob'])
    expect(saved.spec.default_role).toBe('staff')
    expect(saved.spec.issuer).toBe('https://id.example')
  })

  it('removes a shown field the person cleared', () => {
    const saved = formToConfig({ ...federationForm(every), allowedDomains: [], scope: '' })
    expect(saved.spec).not.toHaveProperty('allowed_domains')
    expect(saved.spec).not.toHaveProperty('scope')
  })
})
