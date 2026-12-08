import { describe, expect, it } from 'vitest'
import { keepUnshown } from '../../lib/keepUnshown'
import type { DatasourceConfig, FederationProviderConfig, ModelConfig } from '../../types'
import { buildYaml as buildDatasource, dsToForm, yamlToDatasourceForm } from './datasource'
import { DEFAULT_FEDERATION_FORM, configToForm as federationForm, formProblems, formToConfig } from './federation'
import { buildYaml as buildModel, configToForm as modelForm, modelFileName } from './model'
import { buildRedisYaml, yamlToRedisForm } from './redis'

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

  it('shows issuer, default role, allowed users and pkce, and edits them', () => {
    const form = federationForm(every)
    expect(form).toMatchObject({
      issuer: 'https://id.example', defaultRole: 'staff', allowedUsers: ['alice', 'bob'], pkce: 'on',
    })
    const saved = formToConfig({ ...form, defaultRole: 'viewer', allowedUsers: ['carol'], pkce: 'off' })
    expect(saved.spec).toMatchObject({ default_role: 'viewer', allowed_users: ['carol'], pkce: false })
    const cleared = formToConfig({ ...form, defaultRole: '', allowedUsers: [], pkce: '', issuer: '' })
    for (const key of ['default_role', 'allowed_users', 'pkce', 'issuer']) expect(cleared.spec).not.toHaveProperty(key)
  })

  it('refuses what the server refuses', () => {
    const base = { ...DEFAULT_FEDERATION_FORM, name: 'p', clientId: 'a', clientSecret: 'b' }
    expect(formProblems({ ...base, provider: 'tuvl' })).toEqual([
      "Issuer (the central IAM's https:// address) is required.",
    ])
    expect(formProblems({ ...base, provider: 'tuvl', issuer: 'http://iam.example' })).toHaveLength(1)
    expect(formProblems({ ...base, provider: 'tuvl', issuer: 'https://iam.example' })).toEqual([])
    expect(formProblems({ ...base, provider: 'tuvl', issuer: 'http://localhost:8000' })).toEqual([])
    expect(formProblems({ ...base, provider: 'tuvl', issuer: '${CENTRAL_IAM}' })).toEqual([])
    expect(formProblems({ ...base, provider: 'google', issuer: 'https://iam.example' })).toEqual([
      'Issuer is for provider type tuvl only.',
    ])
    expect(formProblems({ ...base, provider: 'google', allowedUsers: ['x'] })).toHaveLength(1)
    expect(formProblems({ ...base, provider: 'github', allowedUsers: ['x'] })).toEqual([])
  })
})

describe('datasource form', () => {
  const stored = {
    kind: 'DataSource', version: 'v1', enabled: true,
    metadata: { name: 'main_postgres', primary: true },
    spec: {
      type: 'postgresql', driver: 'asyncpg',
      connection: { host: '${PGHOST}', port: '${PGPORT}', database: 'app', username: 'app', password: '${POSTGRES_PASSWORD}', ssl: 'require' },
      pooling: { min_size: 2, max_size: 50, statement_cache_size: 0 },
    },
  } as unknown as DatasourceConfig

  it('keeps the password, placeholders and pool when the description changes', () => {
    const saved = buildDatasource({ ...dsToForm(stored), description: 'edited' })
    expect(saved).toEqual({ ...stored, metadata: { ...stored.metadata, description: 'edited' } })
  })

  it('writes a new password and a numeric port', () => {
    const saved = buildDatasource({ ...dsToForm(stored), password: 's3cret', port: '6543' }) as DatasourceConfig
    expect(saved.spec.connection.password).toBe('s3cret')
    expect(saved.spec.connection.port).toBe(6543)
  })

  it('keeps keys typed in the YAML box', () => {
    const typed = { ...stored, spec: { ...stored.spec, connection: { ...stored.spec.connection, url: '${DATABASE_URL}' } } }
    const saved = buildDatasource(yamlToDatasourceForm(typed)) as DatasourceConfig
    expect(saved.spec.connection.url).toBe('${DATABASE_URL}')
    expect(saved.spec.connection.password).toBe('${POSTGRES_PASSWORD}')
  })
})

describe('redis form', () => {
  const stored = {
    kind: 'RedisConfig', version: 'v1', enabled: true, metadata: { name: 'redis-primary', description: 'sessions' },
    spec: { type: 'redis', connection: { host: 'localhost', port: '${REDIS_PORT:6379}', db: '${REDIS_DB:2}', password: '${REDIS_PASSWORD}', ssl: true } },
  }

  it('changes the host and keeps the password, database and ssl', () => {
    const saved = buildRedisYaml({ ...yamlToRedisForm(stored), host: 'redis.internal' })
    expect(saved).toEqual({ ...stored, spec: { ...stored.spec, connection: { ...stored.spec.connection, host: 'redis.internal' } } })
  })
})

describe('model form', () => {
  const stored = {
    kind: 'ModelDefinition', version: 'v1', enabled: true,
    metadata: { name: 'PurchaseOrder', schema_version: 'v3' },
    spec: {
      tablename: 'purchase_orders', datasource: 'main_postgres',
      access: { read: 'finance:read', write: 'finance:write' },
      api: { crud: ['list', 'get'] },
      fields: [
        { name: 'id', type: 'uuid', primary_key: true },
        { name: 'lines', type: 'integer', default: 0 },
        { name: 'paid', type: 'boolean', default: false },
        { name: 'code', type: 'string', default: '007', min_length: 3 },
      ],
    },
  } as unknown as ModelConfig

  it('round-trips the model with its access rules, routes, version and typed defaults', () => {
    expect(buildModel(modelForm(stored))).toEqual(stored)
  })

  it('types the default of a new field from its type', () => {
    const form = modelForm(stored)
    const fields = [...form.fields, { ...form.fields[1], id: 'n', name: 'count', default: '5', base: undefined }]
    const saved = buildModel({ ...form, fields }) as ModelConfig
    expect(saved.spec.fields.at(-1)).toEqual({ name: 'count', type: 'integer', default: 5, input: true })
  })

  it('names a new file as code generation does', () => {
    expect(modelFileName('PurchaseOrder')).toBe('purchase_order.yaml')
    expect(modelFileName('vendor')).toBe('vendor.yaml')
  })
})
