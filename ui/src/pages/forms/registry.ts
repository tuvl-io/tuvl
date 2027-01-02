import { ApiError } from '../../api'
import type { CollectionEntry, EmbeddingEntry } from '../../types'

export type RegistryKind = 'EmbeddingRegistry' | 'CollectionRegistry'

const LIST_KEY: Record<RegistryKind, string> = { EmbeddingRegistry: 'embeddings', CollectionRegistry: 'collections' }

type Doc = Record<string, unknown>
const isDoc = (v: unknown): v is Doc => typeof v === 'object' && v !== null && !Array.isArray(v)
const text = (v: unknown) => String(v ?? '').trim()

export interface RegistryState<E> {
  entries: E[]
  /** Why the file cannot be read or edited here. */
  error: string | null
  /** The entries are the file's own, so writing them back loses nothing. */
  canSave: boolean
}

function entriesOf<E>(data: unknown, kind: RegistryKind): E[] {
  // an empty file is read as a list of no documents
  if (data === null || (Array.isArray(data) && data.length === 0)) return []
  const key = LIST_KEY[kind]
  const other = `The file is not one ${kind} document, so it cannot be edited here. Edit it as text.`
  if (!isDoc(data) || data.kind !== kind) throw new Error(other)
  if (data.spec !== undefined && data.spec !== null && !isDoc(data.spec)) throw new Error(other)
  const list = data.spec?.[key] ?? []
  if (!Array.isArray(list)) throw new Error(`spec.${key} is not a list. Edit the file as text.`)
  if (!list.every((e) => isDoc(e) && text(e.name))) {
    throw new Error(`An entry of spec.${key} has no name. Edit the file as text.`)
  }
  return list as E[]
}

/** What a registry page may show and save, from the state of the query that reads its file. */
export function registryState<E>(
  query: { data: unknown; error: unknown; isFetching: boolean },
  kind: RegistryKind,
): RegistryState<E> {
  // no file yet: the first save makes it
  const missing = query.error instanceof ApiError && query.error.status === 404
  if (missing) return { entries: [], error: null, canSave: !query.isFetching }
  const failed = query.error ? (query.error instanceof Error ? query.error.message : String(query.error)) : null
  if (query.data === undefined) return { entries: [], error: failed, canSave: false }
  try {
    return { entries: entriesOf<E>(query.data, kind), error: failed, canSave: !failed && !query.isFetching }
  } catch (e) {
    return { entries: [], error: failed ?? (e as Error).message, canSave: false }
  }
}

/** `entries` with `entry` added, or put in the place of the entry named `replaces`. */
export function withEntry<E extends { name: string }>(entries: E[], entry: E, replaces: string | null): E[] {
  if (entries.some((e) => e.name === entry.name && e.name !== replaces)) throw new Error(`'${entry.name}' already exists`)
  if (replaces === null) return [...entries, entry]
  if (!entries.some((e) => e.name === replaces)) throw new Error(`'${replaces}' is no longer in the file`)
  return entries.map((e) => (e.name === replaces ? entry : e))
}

/** The keys of `values` that hold text, trimmed. */
function filled(values: Record<string, unknown>): Record<string, string> {
  return Object.fromEntries(Object.entries(values).map(([k, v]) => [k, text(v)]).filter(([, v]) => v))
}

export function embeddingRegistry(list: EmbeddingEntry[]): object {
  return {
    kind: 'EmbeddingRegistry',
    version: 'v1',
    metadata: { name: 'embeddings' },
    spec: {
      embeddings: list.map((e) => ({
        name: text(e.name),
        ...filled({ provider: e.provider }),
        model: text(e.model),
        dimensions: Number(e.dimensions) || 1536,
        ...filled({ api_base: e.api_base, api_key: e.api_key }),
      })),
    },
  }
}

export function collectionRegistry(list: CollectionEntry[]): object {
  return {
    kind: 'CollectionRegistry',
    version: 'v1',
    metadata: { name: 'collections' },
    spec: {
      collections: list.map((e) => ({
        name: text(e.name),
        ...filled({ description: e.description, embedding: e.embedding, datasource: e.datasource }),
      })),
    },
  }
}
