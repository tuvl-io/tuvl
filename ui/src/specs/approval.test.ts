import { describe, expect, it } from 'vitest'
import { codeComplete, needsCode, typedCode } from './approval'

describe('spec approval', () => {
  it('tells the code request from the approval', () => {
    expect(needsCode({ confirm: 'Type the code shown in the terminal running tuvl dev.' })).toBe(true)
    expect(needsCode({ ok: true, output: 'Approved' })).toBe(false)
  })
  it('reads the code as digits', () => {
    expect(typedCode(' 482-913 ')).toBe('482913')
    expect(codeComplete('482-913')).toBe(true)
    expect(codeComplete('482-91')).toBe(false)
  })
})
