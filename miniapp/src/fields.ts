import type { Field } from './api.ts'

export function initialFieldValue(field: Field, detectTimezone = () => Intl.DateTimeFormat().resolvedOptions().timeZone) {
  if (field.value) return field.value
  if (field.type !== 'timezone') return ''
  try {
    return detectTimezone() ?? ''
  } catch {
    return ''
  }
}
