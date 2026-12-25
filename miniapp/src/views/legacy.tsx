import { useId, useState, type FormEvent } from 'react'
import type { Calendar, Card, Field } from '../api'
import { httpsLink } from '../api'
import { initialFieldValue } from '../fields'
import { Icon } from '../icons'
import { useActivate, useEnv } from './context'
import { t } from '../texts'

/** Значки календаря с сервера (natrium/services/stats.py, CAL_*) и их модификаторы. */
const daySymbols: Record<string, string> = {
  '🟩': 'perfect', '🟨': 'part', '🟦': 'filled', '⬜': 'empty', '❄️': 'frozen', '⏳': 'open', '▫️': 'none',
}

const dayClasses: Record<string, string> = {
  perfect: 'd-p', part: 'd-h', filled: 'd-f', empty: 'd-e', frozen: 'd-z', open: 'd-o', none: 'd-n',
}

/** Легенда календаря из текста `stats.legend`: «🟩 всё выполнено · 🟨 часть · …». */
export function legendItems(text: string | undefined) {
  if (!text) return undefined
  const items = text.split(' · ').map(part => {
    const symbol = Object.keys(daySymbols).find(key => part.trim().startsWith(key))
    return symbol ? { kind: daySymbols[symbol], label: part.trim().slice(symbol.length).trim() } : undefined
  })
  return items.length > 1 && items.every(Boolean) ? items as { kind: string; label: string }[] : undefined
}

function CardField({ field, disabled, hideLabel, onAction }: {
  field: Field
  disabled: boolean
  hideLabel: boolean
  onAction: (action: string, value: string) => void
}) {
  const id = useId()
  const [value, setValue] = useState(() => initialFieldValue(field))
  const options = field.options?.length ? [...new Set(field.options)] : undefined
  if (options && value && !options.includes(value)) options.unshift(value)

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!disabled) onAction(field.action, value)
  }

  return (
    <form className="field" onSubmit={submit}>
      <div className="f">
        <label className={hideLabel ? 'visually-hidden' : undefined} htmlFor={id}>{field.label}</label>
        {options ? (
          <select id={id} className="inp" value={value} disabled={disabled} onChange={event => setValue(event.target.value)}>
            <option value="" disabled>{field.placeholder || t('app.common.choose_option')}</option>
            {options.filter(Boolean).map(option => <option key={option} value={option}>{option}</option>)}
          </select>
        ) : (
          <input id={id} className="inp" type={field.type === 'timezone' ? 'text' : field.type} value={value}
            step={field.type === 'number' ? 'any' : undefined} disabled={disabled}
            placeholder={field.placeholder} autoComplete="off"
            autoCapitalize={field.type === 'timezone' ? 'off' : undefined}
            spellCheck={field.type === 'timezone' ? false : undefined}
            onChange={event => setValue(event.target.value)} />
        )}
      </div>
      <button type="submit" className="b bp" disabled={disabled}>{field.submit}</button>
    </form>
  )
}

const weekdays = [
  ['Пн', 'Понедельник'], ['Вт', 'Вторник'], ['Ср', 'Среда'], ['Чт', 'Четверг'],
  ['Пт', 'Пятница'], ['Сб', 'Суббота'], ['Вс', 'Воскресенье'],
]

function CalendarTable({ calendar, title }: { calendar: Calendar; title: string }) {
  return (
    <table className="month-calendar">
      <caption className="visually-hidden">{title}</caption>
      <thead>
        <tr>
          {weekdays.map(([short, full]) => (
            <th key={full} scope="col"><span aria-hidden="true">{short}</span><span className="visually-hidden">{full}</span></th>
          ))}
        </tr>
      </thead>
      <tbody>
        {calendar.weeks.map((week, row) => (
          <tr key={row}>
            {week.map((cell, column) => (
              <td key={column}>
                {cell && (
                  <>
                    <span className={`day ${dayClasses[daySymbols[cell.symbol] ?? 'none']}`} title={cell.label}>{cell.day}</span>
                    <span className="visually-hidden"> {cell.label}</span>
                  </>
                )}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  )
}

/** Универсальная карточка прежнего контракта: title/text/metrics/actions/field/calendar. */
export function LegacyCard({ card }: { card: Card }) {
  const env = useEnv()
  const activate = useActivate()
  const legend = legendItems(card.text)
  const section = Boolean(card.title) && !card.text && !card.metrics?.length && !card.actions?.length
    && !card.field && !card.calendar
  if (section) return <div className="sec" role="heading" aria-level={2}>{card.title}</div>
  return (
    <article className="card">
      {card.title && <h2>{card.title}</h2>}
      {legend ? (
        <ul className="lg">
          {legend.map(item => <li key={item.kind}><i className={dayClasses[item.kind]} aria-hidden="true" />{item.label}</li>)}
        </ul>
      ) : card.text && <p>{card.text}</p>}
      {card.calendar && <CalendarTable calendar={card.calendar} title={card.title ?? 'Календарь'} />}
      {Boolean(card.metrics?.length) && (
        <dl className="ms">
          {card.metrics?.map((metric, index) => (
            <div className="m" key={index}><dt>{metric.label}</dt><dd>{metric.value}</dd></div>
          ))}
        </dl>
      )}
      {Boolean(card.actions?.length) && (
        <div className="acts">
          {card.actions?.map((action, index) => (
            <button key={index} type="button" disabled={env.disabled || (action.url !== undefined && !httpsLink(action.url))}
              className={`b${action.primary ? ' bp' : ''}${action.selected ? ' sel' : ''}`}
              aria-pressed={action.selected} onClick={() => activate(action)}>
              {action.selected && <Icon name="check" className="b-check" strokeWidth={2.6} />}
              {action.label}
              {action.url !== undefined && <Icon name="external" className="b-ext" />}
            </button>
          ))}
        </div>
      )}
      {card.field && (
        <CardField key={JSON.stringify([card.field.action, card.field.type, card.field.value])}
          field={card.field} disabled={env.disabled} hideLabel={card.title?.trim() === card.field.label.trim()}
          onAction={env.onAction} />
      )}
    </article>
  )
}
