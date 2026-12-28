import type { Field } from './api.ts'
import { serverZone } from './zones.ts'

export function initialFieldValue(field: Field, detectTimezone = () => Intl.DateTimeFormat().resolvedOptions().timeZone) {
  if (field.value) return field.value
  if (field.type !== 'timezone') return ''
  try {
    return serverZone(detectTimezone() ?? '', field.options) ?? ''
  } catch {
    return ''
  }
}
