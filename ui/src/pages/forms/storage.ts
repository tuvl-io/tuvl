import { isMap, parseDocument, stringify, type Document, type YAMLMap } from 'yaml'
import { keepUnshown } from '../../lib/keepUnshown'

/** The `spec` keys the form edits as text (`StoreSpec` in the engine); a blank one is left out of the file. */
export type StoreKey =
  | 'root' | 'bucket' | 'region' | 'endpoint' | 'project' | 'account' | 'container' | 'role_arn'
  | 'access_key' | 'secret_key' | 'session_token' | 'account_key' | 'sas_token' | 'credentials' | 'access_token'
  | 'prefix' | 'max_object_bytes' | 'presign_max_seconds' | 'timeout'

export const PROVIDER_LABEL: Record<string, string> = {
  local: 'Local disk',
  s3: 'S3 / compatible',
  gcs: 'Google Cloud Storage',
  azure: 'Azure Blob',
}

/** Where each provider's objects live, then its credentials: the order the form shows them in. */
export const PROVIDER_KEYS: Record<string, { place: StoreKey[]; secrets: StoreKey[] }> = {
  local: { place: ['root'], secrets: [] },
  s3: {
    place: ['bucket', 'region', 'endpoint'],
    secrets: ['access_key', 'secret_key', 'session_token', 'role_arn'],
  },
  gcs: {
    place: ['bucket', 'project', 'region', 'endpoint'],
    secrets: ['access_key', 'secret_key', 'session_token', 'credentials', 'access_token'],
  },
  azure: { place: ['account', 'container', 'endpoint'], secrets: ['account_key', 'sas_token'] },
}

export const COMMON_KEYS: StoreKey[] = ['prefix', 'max_object_bytes', 'presign_max_seconds', 'timeout']

export const REQUIRED: Record<string, StoreKey[]> = { s3: ['bucket'], gcs: ['bucket'], azure: ['account', 'container'] }
const PATH_STYLE = new Set(['s3', 'gcs'])
const NUMBERS = new Set<StoreKey>(['max_object_bytes', 'presign_max_seconds', 'timeout'])
/** `role_arn` sits with the credentials but is a plain value; these are `${ENV}` references only. */
export const SECRET_KEYS = new Set<StoreKey>([
  'access_key', 'secret_key', 'session_token', 'account_key', 'sas_token', 'credentials', 'access_token',
])
const ALL_KEYS = [...new Set([...Object.values(PROVIDER_KEYS).flatMap((k) => [...k.place, ...k.secrets]), ...COMMON_KEYS])]

const SHOWN = [
  'kind', 'version', 'metadata.name', 'spec.provider', 'spec.readonly', 'spec.path_style',
  ...ALL_KEYS.map((k) => `spec.${k}`),
]

export interface StoreForm {
  name: string
  /** As read: a provider the engine does not know is kept, and reported, rather than replaced. */
  provider: string
  readonly: boolean
  /** '' leaves `path_style` out: path-style with an endpoint, virtual-hosted without. */
  pathStyle: '' | 'on' | 'off'
  spec: Record<StoreKey, string>
  /** The file as it was read (or typed in the YAML box); a save keeps what the form does not show. */
  base?: unknown
}

const blank = Object.fromEntries(ALL_KEYS.map((k) => [k, ''])) as Record<StoreKey, string>

export const DEFAULT_STORE_FORM: StoreForm = {
  name: '',
  provider: 'local',
  readonly: false,
  pathStyle: '',
  spec: { ...blank, root: './data/storage' },
}

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)
const text = (v: unknown) => (v === undefined || v === null ? '' : String(v))

export function storeToForm(doc: unknown): StoreForm {
  const d = isRecord(doc) ? doc : {}
  const metadata = isRecord(d.metadata) ? d.metadata : {}
  const spec = isRecord(d.spec) ? d.spec : {}
  return {
    name: text(metadata.name),
    provider: text(spec.provider) || 'local',
    readonly: spec.readonly === true,
    pathStyle: spec.path_style === true ? 'on' : spec.path_style === false ? 'off' : '',
    spec: Object.fromEntries(ALL_KEYS.map((k) => [k, text(spec[k])])) as Record<StoreKey, string>,
    base: doc,
  }
}

/** The document the form describes. Keys of another provider are dropped, so a provider change leaves none behind. */
export function formToStore(f: StoreForm): Record<string, unknown> {
  const keys = PROVIDER_KEYS[f.provider]
  const spec: Record<string, unknown> = { provider: f.provider }
  for (const key of [...(keys ? [...keys.place, ...keys.secrets] : []), ...COMMON_KEYS]) {
    const value = f.spec[key].trim()
    if (value) spec[key] = NUMBERS.has(key) && /^\d+(\.\d+)?$/.test(value) ? Number(value) : value
  }
  if (f.readonly) spec.readonly = true
  if (f.pathStyle && PATH_STYLE.has(f.provider)) spec.path_style = f.pathStyle === 'on'
  const built = { kind: 'Storage', version: 'v1', metadata: { name: f.name.trim() || 'store' }, spec }
  return keepUnshown(f.base, built, SHOWN)
}

export const showsPathStyle = (provider: string) => PATH_STYLE.has(provider)

function patch(doc: Document, map: YAMLMap, target: Record<string, unknown>): void {
  const current = map.toJSON() as Record<string, unknown>
  for (const key of Object.keys(current)) if (!(key in target)) map.delete(key)
  for (const [key, value] of Object.entries(target)) {
    const node = map.get(key, true)
    if (isRecord(value) && isMap(node)) patch(doc, node, value)
    else if (JSON.stringify(current[key]) !== JSON.stringify(value)) map.set(key, doc.createNode(value))
  }
}

/** The file the form saves: *text* (the file as read) with only what changed rewritten, so its comments stay. */
export function storeText(f: StoreForm, text?: string): string {
  const next = formToStore(f)
  if (text !== undefined) {
    const doc = parseDocument(text)
    if (!doc.errors.length && isMap(doc.contents)) {
      patch(doc, doc.contents, next)
      return doc.toString()
    }
  }
  return stringify(next)
}

const NAME = /^[A-Za-z0-9][A-Za-z0-9_.-]*$/
const REF = /^\$\{[A-Za-z_][A-Za-z0-9_]*(:[^}]*)?\}$/

/** What the engine would refuse, said before a save; the engine's own message follows any it still refuses. */
export function formProblems(f: StoreForm, isNew = false): string[] {
  const problems: string[] = []
  const name = f.name.trim()
  if (!name) problems.push('Name is required.')
  else if (isNew && !NAME.test(name)) problems.push("Name: letters, digits, '.', '-' and '_', starting with a letter or digit.")
  const keys = PROVIDER_KEYS[f.provider]
  if (!keys) {
    problems.push(`Provider '${f.provider}' is not one of ${Object.keys(PROVIDER_KEYS).join(', ')}.`)
    return problems
  }
  for (const key of REQUIRED[f.provider] ?? []) {
    if (!f.spec[key].trim()) problems.push(`${FIELD[key].label} is required for ${PROVIDER_LABEL[f.provider]}.`)
  }
  for (const key of keys.secrets) {
    const value = f.spec[key].trim()
    if (SECRET_KEYS.has(key) && value && !REF.test(value)) {
      problems.push(`${FIELD[key].label} must be an \${ENV_VAR} reference, not a literal.`)
    }
  }
  return problems
}

export const FIELD: Record<StoreKey, { label: string; placeholder: string; hint?: string }> = {
  root: { label: 'Root directory', placeholder: './data/storage', hint: 'Under ./data/, in a hidden directory or outside the project.' },
  bucket: { label: 'Bucket', placeholder: 'acme-invoices' },
  region: { label: 'Region', placeholder: 'eu-west-1' },
  endpoint: { label: 'Endpoint', placeholder: 'https://…', hint: 'For a service other than the provider’s own: MinIO, R2, Oracle, Azurite. https, or http for localhost.' },
  project: { label: 'Project', placeholder: 'my-gcp-project' },
  account: { label: 'Storage account', placeholder: 'acmestorage' },
  container: { label: 'Container', placeholder: 'invoices' },
  role_arn: { label: 'Role ARN', placeholder: 'arn:aws:iam::123456789012:role/app', hint: 'For a web identity (EKS); also read from AWS_ROLE_ARN.' },
  access_key: { label: 'Access key', placeholder: '${AWS_ACCESS_KEY_ID}' },
  secret_key: { label: 'Secret key', placeholder: '${AWS_SECRET_ACCESS_KEY}' },
  session_token: { label: 'Session token', placeholder: '${AWS_SESSION_TOKEN}' },
  account_key: { label: 'Account key', placeholder: '${AZURE_STORAGE_KEY}' },
  sas_token: { label: 'SAS token', placeholder: '${AZURE_SAS_TOKEN}' },
  credentials: { label: 'Service-account JSON', placeholder: '${GOOGLE_APPLICATION_CREDENTIALS}', hint: 'The JSON, or the path to it.' },
  access_token: { label: 'Access token', placeholder: '${GCS_ACCESS_TOKEN}' },
  prefix: { label: 'Prefix', placeholder: 'uploads/', hint: 'Every key lives under it. End it with /.' },
  max_object_bytes: { label: 'Max object bytes', placeholder: '16777216', hint: 'Default 16 MiB, at most 64 MiB.' },
  presign_max_seconds: { label: 'Presign max seconds', placeholder: '3600' },
  timeout: { label: 'Timeout (seconds)', placeholder: '30' },
}

/** Where credentials come from when the fields are blank (the order in docs/storage.md). */
export const CREDENTIALS_HINT: Record<string, string> = {
  s3: 'Blank: AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY, then a web identity, ECS or the EC2 instance role.',
  gcs: 'HMAC keys (they also enable presign), an access token or a service-account JSON; blank: the metadata server (GKE, GCE).',
  azure: 'With neither, a workload identity or the managed identity is used.',
}
