import { keepUnshown, numberOrText } from '../../lib/keepUnshown'

export interface RedisForm {
  enabled: boolean
  host: string
  port: string
  db: string
  /** Blank means "unchanged": the stored password is never sent to the form. */
  password: string
  /** The file as it was read (or typed in the YAML box); a save keeps what the form does not show. */
  base?: unknown
}

export const DEFAULT_REDIS: RedisForm = {
  enabled: true,
  host: '${REDIS_HOST:localhost}',
  port: '${REDIS_PORT:6379}',
  db: '0',
  password: '${REDIS_PASSWORD:}',
}

const SHOWN = [
  'kind', 'version', 'enabled', 'metadata.name', 'spec.type',
  'spec.connection.host', 'spec.connection.port', 'spec.connection.db',
] as const

export function buildRedisYaml(form: RedisForm): object {
  const built = {
    kind: 'RedisConfig',
    version: 'v1',
    enabled: form.enabled,
    metadata: { name: 'redis-primary' },
    spec: {
      type: 'redis',
      connection: {
        host: form.host.trim() || 'localhost',
        port: numberOrText(form.port, 6379),
        db: numberOrText(form.db, 0),
        ...(form.password.trim() ? { password: form.password.trim() } : {}),
      },
    },
  }
  const shown = form.password.trim() ? [...SHOWN, 'spec.connection.password'] : SHOWN
  return keepUnshown(form.base, built, shown)
}

export function yamlToRedisForm(parsed: unknown): RedisForm {
  const doc = (parsed ?? {}) as { enabled?: boolean; spec?: { connection?: Record<string, unknown> } }
  const conn = doc.spec?.connection ?? {}
  return {
    enabled: doc.enabled !== false,
    host: String(conn.host ?? 'localhost'),
    port: String(conn.port ?? 6379),
    db: String(conn.db ?? 0),
    password: '',
    base: parsed,
  }
}
