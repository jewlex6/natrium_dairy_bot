/**
 * Имя пояса, которое примет сервер: старое заменяется действующим. undefined — сервер такого не знает.
 * `options` — список сервера, `aliases` — его словарь старых имён (прежний сервер его не присылает).
 */
export function serverZone(zone: string, options: string[] | undefined, aliases?: Record<string, string>): string | undefined {
  const name = aliases && Object.prototype.hasOwnProperty.call(aliases, zone) ? aliases[zone] : zone
  return !options || options.indexOf(name) >= 0 ? name : undefined
}
