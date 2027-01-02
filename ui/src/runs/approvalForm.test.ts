import { describe, expect, it } from 'vitest'
import { approvalValues } from './approvalForm'

const field = (type: string) => ({ type, required: !type.endsWith('?') })
const one = (type: string, raw?: string | boolean) => approvalValues({ f: field(type) }, raw === undefined ? {} : { f: raw })

describe('approvalValues', () => {
  it('gives each field the value of its type', () => {
    const form = { tags: field('list[str]'), data: field('json'), n: field('int'), x: field('float?'), note: field('str'), ok: field('bool'), to: field('enum[a, b]') }
    const typed = { tags: '["a", "b"]', data: '{"k": 1}', n: '-3', x: '1.5', note: '12', ok: true, to: 'b' }
    expect(approvalValues(form, typed)).toEqual({
      values: { tags: ['a', 'b'], data: { k: 1 }, n: -3, x: 1.5, note: '12', ok: true, to: 'b' }, errors: {},
    })
  })

  it.each([['list[str]', '['], ['list[str]', '"a"'], ['json', '{"a"'], ['json?', 'x'], ['int', '12abc'], ['int', '1.5'], ['float', '-']])(
    'names a %s field whose text is %s', (type, raw) => {
      const { values, errors } = one(type, raw)
      expect(errors.f).toMatch(/^Not (a )?valid/)
      expect(values).toEqual({})
    })

  it('sends an empty field as null, an unticked box as false and cleared text as it is', () => {
    for (const type of ['list[str]', 'json', 'int', 'enum[a]', 'str']) expect(one(type).values.f).toBeNull()
    for (const type of ['list[str]?', 'json', 'int', 'enum[a]', 'str?']) expect(one(type, '').values.f).toBeNull()
    expect(one('str', '').values.f).toBe('')
    expect(one('bool').values.f).toBe(false)
  })
})
