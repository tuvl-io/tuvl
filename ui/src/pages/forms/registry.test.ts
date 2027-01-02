import { describe, expect, it } from 'vitest'
import { ApiError } from '../../api'
import type { CollectionEntry, EmbeddingEntry } from '../../types'
import { collectionRegistry, embeddingRegistry, registryState, withEntry } from './registry'

const file = {
  kind: 'EmbeddingRegistry',
  spec: { embeddings: [{ name: 'one', model: 'openai/a', dimensions: 8 }, { name: 'two', model: 'openai/b', dimensions: 8 }] },
}
const read = (q: { data?: unknown; error?: unknown; isFetching?: boolean }) =>
  registryState<EmbeddingEntry>({ data: q.data, error: q.error ?? null, isFetching: q.isFetching ?? false }, 'EmbeddingRegistry')

describe('registryState', () => {
  it('gives the entries of the file and allows a save', () => {
    const s = read({ data: file })
    expect(s.entries.map((e) => e.name)).toEqual(['one', 'two'])
    expect(s).toMatchObject({ error: null, canSave: true })
  })

  it('shows cached entries while the file is read again, and waits with a save', () => {
    const s = read({ data: file, isFetching: true })
    expect(s.entries).toHaveLength(2)
    expect(s.canSave).toBe(false)
  })

  it('does not allow a save before the file was read', () => {
    expect(read({ isFetching: true })).toEqual({ entries: [], error: null, canSave: false })
  })

  it('reports a read that failed and does not allow a save', () => {
    expect(read({ error: new ApiError(422, 'YAML parse error: line 3', null) })).toEqual({
      entries: [], error: 'YAML parse error: line 3', canSave: false,
    })
    expect(read({ data: file, error: new Error('Failed to fetch') })).toMatchObject({ error: 'Failed to fetch', canSave: false })
  })

  it('starts an empty list for a missing or empty file', () => {
    const empty = { entries: [], error: null, canSave: true }
    expect(read({ error: new ApiError(404, 'File not found.', null) })).toEqual(empty)
    expect(read({ data: file, error: new ApiError(404, 'File not found.', null) })).toEqual(empty)
    expect(read({ data: [] })).toEqual(empty)
    expect(read({ data: { kind: 'EmbeddingRegistry', spec: null } })).toEqual(empty)
  })

  it.each([
    ['several documents', [file, file]],
    ['another kind', { kind: 'EmbeddingConfig', metadata: { name: 'one' }, spec: { model: 'openai/a' } }],
    ['entries that are not a list', { kind: 'EmbeddingRegistry', spec: { embeddings: { one: {} } } }],
    ['an entry without a name', { kind: 'EmbeddingRegistry', spec: { embeddings: [null] } }],
  ])('does not allow a save over a file with %s', (_what, data) => {
    const s = read({ data })
    expect(s.error).toBeTruthy()
    expect(s.canSave).toBe(false)
  })
})

describe('withEntry', () => {
  const list: CollectionEntry[] = [{ name: 'a' }, { name: 'b' }]

  it('adds and replaces, keeping the other entries', () => {
    expect(withEntry(list, { name: 'c' }, null).map((e) => e.name)).toEqual(['a', 'b', 'c'])
    expect(withEntry(list, { name: 'a', description: 'x' }, 'a')).toEqual([{ name: 'a', description: 'x' }, { name: 'b' }])
  })

  it('refuses a second entry of the same name and a replaced entry that is gone', () => {
    expect(() => withEntry(list, { name: 'a' }, null)).toThrow("'a' already exists")
    expect(() => withEntry(list, { name: 'b' }, 'a')).toThrow("'b' already exists")
    expect(() => withEntry(list, { name: 'z' }, 'z')).toThrow('no longer in the file')
  })
})

describe('registry documents', () => {
  it('writes an embedding without a provider as it is documented', () => {
    const entry = { name: 'gateway-embed', model: 'litellm_proxy/embed-alias', dimensions: 1024, api_base: '${URL}', api_key: '${KEY}' }
    expect(embeddingRegistry([entry])).toMatchObject({ kind: 'EmbeddingRegistry', spec: { embeddings: [entry] } })
    expect(embeddingRegistry([{ ...entry, provider: ' openai ' }])).toMatchObject({ spec: { embeddings: [{ provider: 'openai' }] } })
  })

  it('leaves the blank fields of a collection out', () => {
    expect(collectionRegistry([{ name: ' kb ', description: '', embedding: 'e1' }])).toMatchObject({
      spec: { collections: [{ name: 'kb', embedding: 'e1' }] },
    })
  })
})
