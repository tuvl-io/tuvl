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
}

const SHOWN = [
  'kind', 'version', 'enabled', 'metadata.name', 'metadata.description',
  'spec.provider', 'spec.client_id', 'spec.client_secret', 'spec.scope', 'spec.auth_url', 'spec.token_url',
  'spec.userinfo_url', 'spec.tenant_id', 'spec.allowed_domains',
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
