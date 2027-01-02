import type { Approval } from '../runsApi'

type Form = NonNullable<Approval['form']>

/** What the person typed or ticked, by field: text stays text until the form is submitted. */
export type Typed = Record<string, string | boolean>

const baseOf = (type: string) => type.trim().replace(/\?$/, '')

function parse(type: string, raw: string): unknown {
  const base = baseOf(type)
  if (base === 'str') return raw
  if (raw.trim() === '') return null
  if (base === 'int' || base === 'float') {
    const n = Number(raw)
    if (base === 'int' ? !Number.isInteger(n) : !Number.isFinite(n)) throw new Error('not a number')
    return n
  }
  if (base === 'json') return JSON.parse(raw)
  if (base.startsWith('list[')) {
    const list: unknown = JSON.parse(raw)
    if (!Array.isArray(list)) throw new Error('not a list')
    return list
  }
  return raw
}

function problem(type: string): string {
  const base = baseOf(type)
  if (base.startsWith('list[')) return `Not a valid ${base}: write a JSON list, for example ["a", "b"]`
  return base === 'json' ? 'Not valid JSON' : `Not a valid ${base}`
}

/** The values to send for `form`, or a message for each field whose text is not of its type. */
export function approvalValues(form: Form, typed: Typed): { values: Record<string, unknown>; errors: Record<string, string> } {
  const values: Record<string, unknown> = {}
  const errors: Record<string, string> = {}
  for (const [key, { type }] of Object.entries(form)) {
    const raw = typed[key]
    if (baseOf(type) === 'bool') values[key] = raw === true
    else if (typeof raw !== 'string' || (raw === '' && type.endsWith('?'))) values[key] = null
    else {
      try { values[key] = parse(type, raw) } catch { errors[key] = problem(type) }
    }
  }
  return { values, errors }
}
