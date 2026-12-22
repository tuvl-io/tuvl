import { describe, expect, it } from 'vitest'
import { keepUnshown } from '../../lib/keepUnshown'
import type { DatasourceConfig, FederationProviderConfig, ModelConfig } from '../../types'
import { buildYaml as buildDatasource, dsToForm, yamlToDatasourceForm } from './datasource'
import {
  CUSTOM_SCOPE,
  DEFAULT_FEDERATION_FORM,
  builtinUrl,
  configToForm as federationForm,
  formProblems,
  formToConfig,
  newProviderForm,
  switchProvider,
  unusedFields,
} from './federation'
import { buildYaml as buildModel, configToForm as modelForm, modelFileName } from './model'
import { buildRedisYaml, yamlToRedisForm } from './redis'
import { parseYaml } from '../../lib/yaml'
import { DEFAULT_STORE_FORM, formProblems as storeProblems, formToStore, storeText, storeToForm } from './storage'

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
  const doc = (spec: Partial<FederationProviderConfig['spec']>, extra: object = {}): FederationProviderConfig => ({
    kind: 'FederationProvider', version: 'v1', enabled: true,
    metadata: { name: 'p', description: 'Staff sign-in' },
    spec: { provider: 'google', client_id: '${ID}', client_secret: '***', ...spec },
    ...extra,
  })
  const github = doc({
    provider: 'github', scope: 'read:user', auth_url: 'https://a.example', token_url: 'https://t.example',
    userinfo_url: 'https://u.example', allowed_domains: ['example.com'], allowed_users: ['alice', 'bob'],
    default_role: 'staff', pkce: true,
  })
  const central = doc({
    provider: 'tuvl', client_id: 'hr', issuer: 'https://iam.example', publish_roles: true, sync_roles: false,
    local_login: 'admins', allowed_domains: ['example.com'], default_role: 'staff',
  })
  const ready = { ...DEFAULT_FEDERATION_FORM, name: 'p', clientId: 'a', clientSecret: 'b' }

  it('round-trips every key a provider of its type reads, and keys the form does not know', () => {
    expect(formToConfig(federationForm(github))).toEqual(github)
    expect(formToConfig(federationForm(central))).toEqual(central)
    const microsoft = doc({ provider: 'microsoft', tenant_id: 'contoso.onmicrosoft.com', pkce: false })
    expect(formToConfig(federationForm(microsoft))).toEqual(microsoft)
    const noted = { ...central, metadata: { ...central.metadata, owner: 'it' } } as FederationProviderConfig
    expect(formToConfig(federationForm(noted)).metadata).toEqual({ name: 'p', description: 'Staff sign-in', owner: 'it' })
  })

  it('keeps a switch the file reads from the environment until the form sets it', () => {
    const switched = { ...central, enabled: '${CENTRAL_SIGN_IN:false}' }
    const form = federationForm(switched)
    expect(form).toMatchObject({ enabled: true, enabledText: '${CENTRAL_SIGN_IN:false}' })
    expect(formToConfig(form)).toEqual(switched)
    expect(formToConfig({ ...form, enabled: false, enabledText: undefined }).enabled).toBe(false)
    expect(federationForm({ ...central, enabled: 'False' }).enabled).toBe(false)
    expect(federationForm(central).enabledText).toBeUndefined()
  })

  it('reads the central IAM options', () => {
    expect(federationForm(central)).toMatchObject({ publishRoles: 'on', syncRoles: 'off', localLogin: 'admins' })
    expect(federationForm(doc({ provider: 'tuvl', local_login: false })).localLogin).toBe('off')
    const cleared = formToConfig({ ...federationForm(central), publishRoles: '', syncRoles: '', localLogin: '' })
    for (const key of ['publish_roles', 'sync_roles', 'local_login']) expect(cleared.spec).not.toHaveProperty(key)
  })

  it('leaves out what the type does not use, and names it', () => {
    const stale = federationForm(doc({
      provider: 'tuvl', issuer: 'https://iam.example', scope: 'openid email profile', auth_url: 'https://a.example', pkce: false,
    }))
    expect(unusedFields(stale)).toEqual(['scope', 'auth_url', 'pkce'])
    expect(formToConfig(stale).spec).toEqual({
      provider: 'tuvl', client_id: '${ID}', client_secret: '***', issuer: 'https://iam.example',
    })
    expect(unusedFields(federationForm(doc({ tenant_id: 'x' })))).toEqual(['tenant_id'])
    expect(unusedFields(federationForm(github))).toEqual([])
  })

  it('starts a new provider of each type with its own name and settings, not those of the type before', () => {
    const google = newProviderForm()
    expect(google).toMatchObject({ provider: 'google', name: 'google', scope: '' })
    expect(switchProvider(google, 'github')).toMatchObject({ provider: 'github', name: 'github', scope: '' })
    expect(switchProvider(google, 'custom')).toMatchObject({ name: 'sso', scope: CUSTOM_SCOPE })
    const typed = { ...google, name: 'staff', description: 'd', clientId: 'x', issuer: 'https://iam.example', allowedUsers: ['a'] }
    const central = switchProvider({ ...typed, provider: 'tuvl', name: 'central' }, 'google')
    expect(central).toMatchObject({ name: 'google', issuer: '', allowedUsers: [], clientId: 'x', description: 'd' })
    expect(switchProvider(typed, 'tuvl')).toMatchObject({ provider: 'tuvl', name: 'staff', scope: '', issuer: '' })
  })

  it('keeps a name read from a file as it is written', () => {
    const named = doc({}, { metadata: { name: 'Google-Staff' } })
    expect(formToConfig(federationForm(named)).metadata.name).toBe('Google-Staff')
    expect(formToConfig({ ...newProviderForm(), name: 'Staff Sign In' }).metadata.name).toBe('staff_sign_in')
  })

  it('shows each type its built-in addresses', () => {
    expect(builtinUrl('google', 'token_url')).toBe('https://oauth2.googleapis.com/token')
    expect(builtinUrl('microsoft', 'auth_url', 'contoso')).toBe('https://login.microsoftonline.com/contoso/oauth2/v2.0/authorize')
    expect(builtinUrl('microsoft', 'auth_url')).toContain('/common/')
    expect(builtinUrl('custom', 'auth_url')).toBeUndefined()
    expect(builtinUrl('tuvl', 'auth_url')).toBeUndefined()
  })

  it('refuses what the server refuses', () => {
    expect(formProblems({ ...ready, name: '', clientId: ' ', clientSecret: '' })).toEqual([
      'Name is required.', 'Client ID is required.', 'Client secret is required.',
    ])
    expect(formProblems({ ...ready, name: 'a/b' }, true)[0]).toMatch(/^Name may use/)
    expect(formProblems({ ...ready, name: 'google' }, true, ['google'])).toEqual(["A provider named 'google' exists already."])
    expect(formProblems({ ...ready, name: 'google' }, false, ['google'])).toEqual([])
    expect(formProblems({ ...ready, provider: 'okta' })).toEqual([
      "Provider type 'okta' is not one of google, github, microsoft, custom, tuvl.",
    ])

    const tuvl = { ...ready, provider: 'tuvl' }
    expect(formProblems(tuvl)).toEqual(["Issuer (the central IAM's https:// address) is required."])
    expect(formProblems({ ...tuvl, issuer: 'http://iam.example' })).toHaveLength(1)
    for (const issuer of ['https://iam.example', 'http://localhost:8000', '${CENTRAL_IAM}']) {
      expect(formProblems({ ...tuvl, issuer })).toEqual([])
    }
    expect(formProblems({ ...tuvl, issuer: 'https://iam.example', clientId: '' })).toEqual([
      'Client ID (the client name at the central IAM) is required.',
    ])

    const tuvlOnly = 'Issuer, sync roles, publish roles and local sign-in are for provider type tuvl only.'
    expect(formProblems({ ...ready, issuer: 'https://iam.example' })).toEqual([tuvlOnly])
    expect(formProblems({ ...ready, localLogin: 'all' })).toEqual([tuvlOnly])

    expect(formProblems({ ...ready, provider: 'custom' })).toEqual([
      'Authorization URL is required for a custom provider.', 'Token URL is required for a custom provider.',
      'Userinfo URL is required for a custom provider.', 'Scope is required for a custom provider.',
    ])
    const custom = {
      ...ready, provider: 'custom', scope: 'openid email', authUrl: 'https://idp.example/a',
      tokenUrl: 'https://idp.example/t', userinfoUrl: 'http://localhost:9000/u',
    }
    expect(formProblems(custom)).toEqual([])
    expect(formProblems({ ...ready, tokenUrl: 'http://idp.example/t' })).toEqual([
      'Token URL must be an https:// address (http:// only to this machine).',
    ])

    expect(formProblems({ ...ready, allowedUsers: ['x'] })).toHaveLength(1)
    expect(formProblems({ ...ready, provider: 'github', allowedUsers: ['x'] })).toEqual([])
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

describe('storage form', () => {
  const s3 = {
    kind: 'Storage', version: 'v1', metadata: { name: 'invoices' },
    spec: {
      provider: 's3', bucket: 'acme', region: 'eu-west-1', endpoint: 'https://s3.example', path_style: true,
      access_key: '${AWS_ACCESS_KEY_ID}', secret_key: '${AWS_SECRET_ACCESS_KEY}', prefix: 'invoices/',
      readonly: true, max_object_bytes: 1048576, timeout: 12.5,
    },
  }

  it('round-trips every key the form shows', () => {
    expect(formToStore(storeToForm(s3))).toEqual(s3)
  })

  it('drops the keys of the provider it leaves and keeps the ones it does not show', () => {
    const doc = { ...s3, metadata: { name: 'invoices', owner: 'finance' } }
    const local = formToStore({ ...storeToForm(doc), provider: 'local' })
    expect(local.metadata).toEqual({ name: 'invoices', owner: 'finance' })
    expect(local.spec).toEqual({
      provider: 'local', prefix: 'invoices/', readonly: true, max_object_bytes: 1048576, timeout: 12.5,
    })
  })

  it('keeps a provider it does not know, and says so', () => {
    const form = storeToForm({ metadata: { name: 'x' }, spec: { provider: 'oci', bucket: 'b' } })
    expect(form.provider).toBe('oci')
    expect(storeProblems(form)).toEqual(["Provider 'oci' is not one of local, s3, gcs, azure."])
  })

  it('refuses what the engine refuses', () => {
    expect(storeProblems({ ...DEFAULT_STORE_FORM })).toEqual(['Name is required.'])
    expect(storeProblems({ ...DEFAULT_STORE_FORM, name: '.hidden' }, true)[0]).toMatch(/^Name: letters/)
    const s3form = { ...DEFAULT_STORE_FORM, name: 'x', provider: 's3' }
    expect(storeProblems(s3form)).toEqual(['Bucket is required for S3 / compatible.'])
    const literal = { ...s3form, spec: { ...s3form.spec, bucket: 'b', access_key: 'AKIA123', role_arn: 'arn:aws:iam::1:role/r' } }
    expect(storeProblems(literal)).toEqual(['Access key must be an ${ENV_VAR} reference, not a literal.'])
    expect(storeProblems({ ...DEFAULT_STORE_FORM, name: 'x', provider: 'azure' })).toEqual([
      'Storage account is required for Azure Blob.',
      'Container is required for Azure Blob.',
    ])
  })

  const file = [
    '# invoices from the ERP',
    'kind: Storage',
    'version: v1',
    'metadata:',
    '  name: invoices',
    '  owner: finance',
    'spec:',
    '  provider: s3',
    '  bucket: acme # the EU bucket',
    '  region: eu-west-1',
    '  access_key: ${AWS_ACCESS_KEY_ID}',
    '',
  ].join('\n')

  it('rewrites only what changed, so comments and other keys stay', () => {
    const form = storeToForm(parseYaml(file))
    const out = storeText({ ...form, spec: { ...form.spec, region: 'eu-central-1', access_key: '' } }, file)
    expect(out).toContain('# invoices from the ERP')
    expect(out).toContain('bucket: acme # the EU bucket')
    expect(out).toContain('region: eu-central-1')
    expect(out).toContain('owner: finance')
    expect(out).not.toContain('access_key')
    expect(storeText(form, file)).toBe(file)
  })

  it('writes a new store from the form', () => {
    expect(parseYaml(storeText({ ...DEFAULT_STORE_FORM, name: 'files' }))).toEqual({
      kind: 'Storage', version: 'v1', metadata: { name: 'files' }, spec: { provider: 'local', root: './data/storage' },
    })
  })
})
