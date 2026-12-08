import { keepUnshown, numberOrText } from '../../lib/keepUnshown'
import type { DatasourceConfig } from '../../types'

export interface DatasourceForm {
  dsName: string
  description: string
  enabled: boolean
  host: string
  port: string
  database: string
  username: string
  /** Blank when editing means "unchanged": the stored password is never sent to the form. */
  password: string
  /** The file as it was read (or typed in the YAML box); a save keeps what the form does not show. */
  base?: unknown
}

export const DEFAULT_DATASOURCE_FORM: DatasourceForm = {
  dsName: '',
  description: '',
  enabled: true,
  host: 'localhost',
  port: '5432',
  database: '',
  username: 'postgres',
  password: '',
}

const SHOWN = [
  'kind', 'version', 'enabled', 'metadata.name', 'metadata.description',
  'spec.connection.host', 'spec.connection.port', 'spec.connection.database', 'spec.connection.username',
] as const

interface DatasourceDoc {
  enabled?: boolean
  metadata?: { name?: unknown; description?: unknown }
  spec?: { connection?: Record<string, unknown> }
}

const text = (v: unknown, fallback = '') => (v === undefined || v === null ? fallback : String(v))

/** The form for a stored datasource; its password stays in the file. */
export function dsToForm(ds: DatasourceConfig): DatasourceForm {
  return { ...yamlToDatasourceForm(ds), password: '' }
}

/** The form for a document typed in the YAML box, password included. */
export function yamlToDatasourceForm(doc: unknown): DatasourceForm {
  const d = (doc ?? {}) as DatasourceDoc
  const conn = d.spec?.connection ?? {}
  return {
    dsName: text(d.metadata?.name),
    description: text(d.metadata?.description),
    enabled: d.enabled !== false,
    host: text(conn.host),
    port: text(conn.port, '5432'),
    database: text(conn.database),
    username: text(conn.username),
    password: text(conn.password),
    base: doc,
  }
}

export function buildYaml(form: DatasourceForm): object {
  const built = {
    kind: 'DataSource',
    version: 'v1',
    enabled: form.enabled,
    metadata: {
      name: form.dsName.trim() || 'datasource',
      ...(form.description.trim() && { description: form.description.trim() }),
    },
    spec: {
      type: 'postgresql',
      driver: 'asyncpg',
      connection: {
        host: form.host.trim(),
        port: numberOrText(form.port, 5432),
        database: form.database.trim(),
        username: form.username.trim(),
        password: form.password,
      },
      pooling: { min_size: 5, max_size: 20 },
    },
  }
  const shown = form.password ? [...SHOWN, 'spec.connection.password'] : SHOWN
  return keepUnshown(form.base, built, shown)
}
