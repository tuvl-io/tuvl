import { keepUnshown } from '../../lib/keepUnshown'
import type { FederationProviderConfig } from '../../types'

export const PROVIDER_TYPES = ['google', 'github', 'microsoft', 'custom', 'tuvl'] as const
export type ProviderType = (typeof PROVIDER_TYPES)[number]

type UrlKey = 'auth_url' | 'token_url' | 'userinfo_url'

/** What a provider type asks for. `scope` and `urls` are the engine's built-in values (`_BUILTIN_URLS`). */
export interface ProviderInfo {
  label: string
  /** The name a new provider of this type starts with. */
  name: string
  description: string
  clientId: string
  clientIdHint: string
  clientSecret: string
  scope?: string
  urls?: Record<UrlKey, string>
  /** Where the redirect URI is registered. */
  redirect: string
}

export const PROVIDERS: Record<ProviderType, ProviderInfo> = {
  google: {
    label: 'Google',
    name: 'google',
    description: 'Staff sign-in with Google',
    clientId: '${GOOGLE_CLIENT_ID}',
    clientIdHint: 'The OAuth client ID from the Google Cloud console (APIs & Services → Credentials).',
    clientSecret: '${GOOGLE_CLIENT_SECRET}',
    scope: 'openid email profile',
    urls: {
      auth_url: 'https://accounts.google.com/o/oauth2/v2/auth',
      token_url: 'https://oauth2.googleapis.com/token',
      userinfo_url: 'https://openidconnect.googleapis.com/v1/userinfo',
    },
    redirect: 'In the Google Cloud console: Credentials → the OAuth client → Authorized redirect URIs.',
  },
  github: {
    label: 'GitHub',
    name: 'github',
    description: 'Sign in with GitHub',
    clientId: '${GITHUB_CLIENT_ID}',
    clientIdHint: 'The Client ID of a GitHub OAuth app (Settings → Developer settings → OAuth Apps).',
    clientSecret: '${GITHUB_CLIENT_SECRET}',
    scope: 'read:user user:email',
    urls: {
      auth_url: 'https://github.com/login/oauth/authorize',
      token_url: 'https://github.com/login/oauth/access_token',
      userinfo_url: 'https://api.github.com/user',
    },
    redirect: "In the GitHub OAuth app's settings: Authorization callback URL.",
  },
  microsoft: {
    label: 'Microsoft Entra ID',
    name: 'microsoft',
    description: 'Sign in with Microsoft',
    clientId: '${MICROSOFT_CLIENT_ID}',
    clientIdHint: 'The Application (client) ID of an app registration in Microsoft Entra ID.',
    clientSecret: '${MICROSOFT_CLIENT_SECRET}',
    scope: 'openid email profile User.Read',
    urls: {
      auth_url: 'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize',
      token_url: 'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token',
      userinfo_url: 'https://graph.microsoft.com/oidc/userinfo',
    },
    redirect: 'In the Microsoft Entra admin center: App registrations → the app → Authentication → Web redirect URIs.',
  },
  custom: {
    label: 'Custom OAuth2 / OpenID Connect',
    name: 'sso',
    description: 'Sign in with your identity provider',
    clientId: '${SSO_CLIENT_ID}',
    clientIdHint: 'The client ID your identity provider gave this application.',
    clientSecret: '${SSO_CLIENT_SECRET}',
    redirect: "In your identity provider's settings for this client: the redirect (callback) URI.",
  },
  tuvl: {
    label: 'tuvl central IAM',
    name: 'central',
    description: 'Corporate sign-in',
    clientId: 'hr',
    clientIdHint: "This application's client at the central IAM: the name of its OIDCClient (clients/<name>.yaml there).",
    clientSecret: '${CENTRAL_CLIENT_SECRET}',
    redirect: "At the central IAM: the client's redirect_uris, in its OIDCClient file.",
  },
}

/** A custom provider has no built-in scope; this one suits an OpenID Connect provider. */
export const CUSTOM_SCOPE = 'openid email profile'

export const isProviderType = (p: string): p is ProviderType => (PROVIDER_TYPES as readonly string[]).includes(p)

/** The built-in address the engine uses for *key* when the file gives none (Microsoft's with its tenant). */
export function builtinUrl(provider: string, key: UrlKey, tenant = ''): string | undefined {
  const url = isProviderType(provider) ? PROVIDERS[provider].urls?.[key] : undefined
  return url?.replace('{tenant}', tenant.trim() || 'common')
}

export type TriState = '' | 'on' | 'off'

export interface FederationForm {
  name: string
  description: string
  enabled: boolean
  /** `enabled` as the file writes it when that is text (a `${VAR}` reference); a save keeps it. */
  enabledText?: string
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
  pkce: TriState
  /** The central IAM's address, for `provider: tuvl`; the next three are its options ('' = the default). */
  issuer: string
  syncRoles: TriState
  publishRoles: TriState
  localLogin: '' | 'off' | 'admins' | 'all'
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
  syncRoles: '',
  publishRoles: '',
  localLogin: '',
}

/** Providers that use PKCE when the file does not say (`_PKCE_BY_DEFAULT` in the engine); tuvl always does. */
export const PKCE_BY_DEFAULT = new Set(['google', 'microsoft', 'tuvl'])

/** A new provider of *provider*'s type, with its name and (for custom) a scope filled in. */
export function newProviderForm(provider: ProviderType = 'google'): FederationForm {
  return switchProvider({ ...DEFAULT_FEDERATION_FORM, provider }, provider)
}

/** A new provider changing type: that type's settings start afresh; the name follows unless one was typed,
 * and description, credentials, allowed domains and default role stay. */
export function switchProvider(f: FederationForm, provider: string): FederationForm {
  const from = isProviderType(f.provider) ? PROVIDERS[f.provider].name : ''
  const to = isProviderType(provider) ? PROVIDERS[provider].name : ''
  return {
    ...f,
    provider,
    name: !f.name.trim() || f.name === from ? to : f.name,
    scope: provider === 'custom' ? CUSTOM_SCOPE : '',
    authUrl: '',
    tokenUrl: '',
    userinfoUrl: '',
    tenantId: '',
    allowedUsers: [],
    pkce: '',
    issuer: '',
    syncRoles: '',
    publishRoles: '',
    localLogin: '',
  }
}

const SHOWN = [
  'kind', 'version', 'enabled', 'metadata.name', 'metadata.description',
  'spec.provider', 'spec.client_id', 'spec.client_secret', 'spec.scope', 'spec.auth_url', 'spec.token_url',
  'spec.userinfo_url', 'spec.tenant_id', 'spec.allowed_domains', 'spec.allowed_users', 'spec.default_role',
  'spec.pkce', 'spec.issuer', 'spec.publish_roles', 'spec.sync_roles', 'spec.local_login',
] as const

const text = (v: unknown) => (v === undefined || v === null ? '' : String(v))

/** Whether a document's `enabled` leaves it on. Text is read by the engine when the file loads: only
 * `false` is known to be off here, a `${VAR}` reference is decided by the environment. */
export const isOn = (enabled: unknown) =>
  typeof enabled === 'string' ? enabled.trim().toLowerCase() !== 'false' : enabled !== false
const triState = (v: unknown): TriState => (v === true ? 'on' : v === false ? 'off' : '')

export function configToForm(cfg: FederationProviderConfig): FederationForm {
  const spec: Partial<FederationProviderConfig['spec']> = cfg?.spec ?? {}
  const login = spec.local_login === false ? 'off' : text(spec.local_login)
  return {
    name: text(cfg?.metadata?.name),
    description: text(cfg?.metadata?.description),
    enabled: isOn(cfg?.enabled),
    ...(typeof cfg?.enabled === 'string' ? { enabledText: cfg.enabled } : {}),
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
    pkce: triState(spec.pkce),
    issuer: text(spec.issuer),
    syncRoles: triState(spec.sync_roles),
    publishRoles: triState(spec.publish_roles),
    localLogin: login === 'off' || login === 'admins' || login === 'all' ? login : '',
    base: cfg,
  }
}

/** The fields the form holds that the provider's type does not use: a save leaves them out. */
export function unusedFields(f: FederationForm): string[] {
  const unused: string[] = []
  if (f.provider === 'tuvl') {
    // the issuer's discovery document gives the addresses and scope, and PKCE is always used
    const held = { scope: f.scope, auth_url: f.authUrl, token_url: f.tokenUrl, userinfo_url: f.userinfoUrl, pkce: f.pkce }
    for (const [key, value] of Object.entries(held)) if (value) unused.push(key)
  }
  if (f.tenantId && f.provider !== 'microsoft' && isProviderType(f.provider)) unused.push('tenant_id')
  return unused
}

export function formToConfig(f: FederationForm): FederationProviderConfig {
  const unused = new Set(unusedFields(f))
  const spec: FederationProviderConfig['spec'] = {
    provider: f.provider,
    client_id: f.clientId,
    client_secret: f.clientSecret,
  }
  const put = (key: keyof FederationProviderConfig['spec'], value: unknown) => {
    if (!unused.has(key)) Object.assign(spec, { [key]: value })
  }
  if (f.issuer) spec.issuer = f.issuer
  if (f.scope) put('scope', f.scope)
  if (f.authUrl) put('auth_url', f.authUrl)
  if (f.tokenUrl) put('token_url', f.tokenUrl)
  if (f.userinfoUrl) put('userinfo_url', f.userinfoUrl)
  if (f.tenantId) put('tenant_id', f.tenantId)
  if (f.allowedDomains.length) spec.allowed_domains = f.allowedDomains
  if (f.allowedUsers.length) spec.allowed_users = f.allowedUsers
  if (f.defaultRole) spec.default_role = f.defaultRole
  if (f.pkce) put('pkce', f.pkce === 'on')
  if (f.publishRoles) spec.publish_roles = f.publishRoles === 'on'
  if (f.syncRoles) spec.sync_roles = f.syncRoles === 'on'
  if (f.localLogin) spec.local_login = f.localLogin
  const built: FederationProviderConfig = {
    kind: 'FederationProvider',
    version: 'v1',
    enabled: f.enabledText ?? f.enabled,
    metadata: {
      name: providerName(f),
      ...(f.description ? { description: f.description } : {}),
    },
    spec,
  }
  return keepUnshown(f.base, built, SHOWN)
}

/** The name as it is saved: the file name and the `/auth/oauth/<name>/…` path. A name read from a file
 * stays as it is written there. */
export const providerName = (f: FederationForm) =>
  f.base && f.name === f.base.metadata?.name ? f.name : f.name.trim().replace(/\s+/g, '_').toLowerCase()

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

export const URL_LABEL: Record<UrlKey, string> = {
  auth_url: 'Authorization URL',
  token_url: 'Token URL',
  userinfo_url: 'Userinfo URL',
}

const TUVL_ONLY = 'Issuer, sync roles, publish roles and local sign-in are for provider type tuvl only.'

/** What the server would refuse in this form (`provider_problems` in the engine, strict). *taken* are the
 * names in use, for a new provider. An issuer given as `${VAR}` is checked when the provider loads. */
export function formProblems(f: FederationForm, isNew = false, taken: readonly string[] = []): string[] {
  const problems: string[] = []
  const name = providerName(f)
  if (!name) problems.push('Name is required.')
  else if (isNew && !/^[A-Za-z0-9_.-]+$/.test(name)) {
    problems.push('Name may use letters, digits, _, - and . only: it is the file name and part of the redirect URI.')
  } else if (isNew && taken.includes(name)) problems.push(`A provider named '${name}' exists already.`)
  if (!isProviderType(f.provider)) {
    problems.push(`Provider type '${f.provider}' is not one of ${PROVIDER_TYPES.join(', ')}.`)
  }
  if (!f.clientId.trim()) problems.push(f.provider === 'tuvl' ? 'Client ID (the client name at the central IAM) is required.' : 'Client ID is required.')
  if (!f.clientSecret.trim()) problems.push('Client secret is required.')
  if (f.allowedUsers.length && f.provider !== 'github') {
    problems.push('Allowed users works for GitHub only; use allowed domains for other providers.')
  }
  if (f.provider === 'tuvl') {
    const issuer = f.issuer.trim()
    if (!/\$\{[^}]+\}/.test(issuer) && !isEndpoint(issuer)) problems.push("Issuer (the central IAM's https:// address) is required.")
  } else if (f.issuer || f.syncRoles || f.publishRoles || f.localLogin) {
    problems.push(TUVL_ONLY)
  }
  if (f.provider !== 'tuvl') {
    const urls: [UrlKey, string][] = [['auth_url', f.authUrl], ['token_url', f.tokenUrl], ['userinfo_url', f.userinfoUrl]]
    for (const [key, value] of urls) {
      if (!value.trim()) {
        if (f.provider === 'custom') problems.push(`${URL_LABEL[key]} is required for a custom provider.`)
      } else if (!isEndpoint(value.trim())) {
        problems.push(`${URL_LABEL[key]} must be an https:// address (http:// only to this machine).`)
      }
    }
    if (f.provider === 'custom' && !f.scope.trim()) problems.push('Scope is required for a custom provider.')
  }
  return problems
}
