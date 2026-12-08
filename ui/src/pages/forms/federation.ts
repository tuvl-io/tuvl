import { keepUnshown } from '../../lib/keepUnshown'
import type { FederationProviderConfig } from '../../types'

export interface FederationForm {
  name: string
  description: string
  enabled: boolean
  provider: string
  clientId: string
  clientSecret: string
  scope: string
  authUrl: string
  tokenUrl: string
  userinfoUrl: string
  tenantId: string
  allowedDomains: string[]
  /** GitHub login handles; the server refuses the list for other providers. */
  allowedUsers: string[]
  defaultRole: string
  /** '' leaves `pkce` out: the provider's default. */
  pkce: '' | 'on' | 'off'
  /** The central IAM's address, for `provider: tuvl`. */
  issuer: string
  /** The provider as it was read (or typed in the YAML box); a save keeps what the form does not show. */
  base?: FederationProviderConfig
}

export const DEFAULT_FEDERATION_FORM: FederationForm = {
  name: '',
  description: '',
  enabled: true,
  provider: 'google',
  clientId: '',
  clientSecret: '',
  scope: '',
  authUrl: '',
  tokenUrl: '',
  userinfoUrl: '',
  tenantId: '',
  allowedDomains: [],
  allowedUsers: [],
  defaultRole: '',
  pkce: '',
  issuer: '',
}

/** Providers that use PKCE when the file does not say (`_PKCE_BY_DEFAULT` in the engine). */
export const PKCE_BY_DEFAULT = new Set(['google', 'microsoft', 'tuvl'])

const SHOWN = [
  'kind', 'version', 'enabled', 'metadata.name', 'metadata.description',
  'spec.provider', 'spec.client_id', 'spec.client_secret', 'spec.scope', 'spec.auth_url', 'spec.token_url',
  'spec.userinfo_url', 'spec.tenant_id', 'spec.allowed_domains', 'spec.allowed_users', 'spec.default_role',
  'spec.pkce', 'spec.issuer',
] as const

const text = (v: unknown) => (v === undefined || v === null ? '' : String(v))

export function configToForm(cfg: FederationProviderConfig): FederationForm {
  const spec: Partial<FederationProviderConfig['spec']> = cfg?.spec ?? {}
  return {
    name: text(cfg?.metadata?.name),
    description: text(cfg?.metadata?.description),
    enabled: cfg?.enabled !== false,
    provider: text(spec.provider) || 'google',
    clientId: text(spec.client_id),
    clientSecret: text(spec.client_secret),
    scope: text(spec.scope),
    authUrl: text(spec.auth_url),
    tokenUrl: text(spec.token_url),
    userinfoUrl: text(spec.userinfo_url),
    tenantId: text(spec.tenant_id),
    allowedDomains: Array.isArray(spec.allowed_domains) ? spec.allowed_domains.map(String) : [],
    allowedUsers: Array.isArray(spec.allowed_users) ? spec.allowed_users.map(String) : [],
    defaultRole: text(spec.default_role),
    pkce: spec.pkce === true ? 'on' : spec.pkce === false ? 'off' : '',
    issuer: text(spec.issuer),
    base: cfg,
  }
}

export function formToConfig(f: FederationForm): FederationProviderConfig {
  const spec: FederationProviderConfig['spec'] = {
    provider: f.provider,
    client_id: f.clientId,
    client_secret: f.clientSecret,
  }
  if (f.scope) spec.scope = f.scope
  if (f.authUrl) spec.auth_url = f.authUrl
  if (f.tokenUrl) spec.token_url = f.tokenUrl
  if (f.userinfoUrl) spec.userinfo_url = f.userinfoUrl
  if (f.tenantId) spec.tenant_id = f.tenantId
  if (f.allowedDomains.length) spec.allowed_domains = f.allowedDomains
  if (f.allowedUsers.length) spec.allowed_users = f.allowedUsers
  if (f.defaultRole) spec.default_role = f.defaultRole
  if (f.pkce) spec.pkce = f.pkce === 'on'
  if (f.issuer) spec.issuer = f.issuer
  const built: FederationProviderConfig = {
    kind: 'FederationProvider',
    version: 'v1',
    enabled: f.enabled,
    metadata: {
      name: f.name.trim().replace(/\s+/g, '_').toLowerCase(),
      ...(f.description ? { description: f.description } : {}),
    },
    spec,
  }
  return keepUnshown(f.base, built, SHOWN)
}

const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]'])

/** https, or plain http to this machine: what the engine accepts as a provider address. */
export function isEndpoint(url: string): boolean {
  if (/\s/.test(url)) return false
  try {
    const u = new URL(url)
    if (!u.hostname || u.username || u.password) return false
    return u.protocol === 'https:' || (u.protocol === 'http:' && LOCAL_HOSTS.has(u.hostname))
  } catch {
    return false
  }
}

/** What the server would refuse in this form (`provider_problems` in the engine). A `${VAR}` issuer is
 * checked by the server once the variable is read. */
export function formProblems(f: FederationForm): string[] {
  const problems: string[] = []
  if (f.allowedUsers.length && f.provider !== 'github') {
    problems.push('Allowed users works for GitHub only; use allowed domains for other providers.')
  }
  if (f.provider === 'tuvl') {
    const issuer = f.issuer.trim()
    if (!/\$\{[^}]+\}/.test(issuer) && !isEndpoint(issuer)) problems.push("Issuer (the central IAM's https:// address) is required.")
  } else if (f.issuer) {
    problems.push('Issuer is for provider type tuvl only.')
  }
  return problems
}
