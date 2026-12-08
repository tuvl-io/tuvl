import type { SpecApproveAnswer } from '../devApi'

/** The server asks for the code shown in the terminal running `tuvl dev`. */
export const needsCode = (answer: SpecApproveAnswer): answer is { confirm: string } => 'confirm' in answer

/** What the person typed, as the server compares it: digits only, `482913` and `482-913` alike. */
export const typedCode = (text: string): string => text.replace(/\D/g, '')

/** A code is complete at six digits. */
export const codeComplete = (text: string): boolean => typedCode(text).length === 6
