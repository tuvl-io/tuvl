type Doc = Record<string, unknown>

const isDoc = (v: unknown): v is Doc => typeof v === 'object' && v !== null && !Array.isArray(v)

/**
 * The document a form page saves: `base` (the file as it was read) with each path in `shown` set from `built`
 * (the form's own document) or removed when `built` has no value there. Keys the form does not show are kept.
 * Without a `base` (a new file) the form's document is returned as it is.
 */
export function keepUnshown<T>(base: unknown, built: T, shown: readonly string[]): T {
  if (!isDoc(base)) return built
  const out: Doc = structuredClone(base)
  for (const path of shown) {
    const keys = path.split('.')
    let from: unknown = built
    for (const k of keys) from = isDoc(from) ? from[k] : undefined
    let into: Doc | undefined = out
    for (const k of keys.slice(0, -1)) {
      if (!isDoc(into[k])) {
        if (from === undefined) { into = undefined; break }
        into[k] = {}
      }
      into = into[k] as Doc
    }
    if (!into) continue
    const leaf = keys[keys.length - 1]
    if (from === undefined) delete into[leaf]
    else into[leaf] = structuredClone(from)
  }
  return out as T
}

/** A number typed into a text field, kept as text when it is not one (`${PGPORT}`, `${REDIS_DB:2}`). */
export function numberOrText(text: string, fallback: number): number | string {
  const t = text.trim()
  if (!t) return fallback
  return /^\d+$/.test(t) ? Number(t) : t
}
