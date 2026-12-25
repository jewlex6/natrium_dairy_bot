import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import test from 'node:test'
import { embeddedTexts, parts, plural, setTexts, t } from '../src/texts.ts'

test('factory texts with placeholders; a stray brace stays text', () => {
  setTexts({})
  assert.equal(t('app.home.week_stage', { week: 3, stage: '1' }), 'Неделя 3 · Этап 1')
  setTexts({ 'app.home.week_stage': 'Неделя {week} {' })
  assert.equal(t('app.home.week_stage', { week: 3, stage: '1' }), 'Неделя 3 {')
})

test('overrides replace the previous set entirely', () => {
  setTexts({ 'app.nav.home': 'Дом' })
  assert.equal(t('app.nav.home'), 'Дом')
  setTexts(undefined)
  assert.equal(t('app.nav.home'), 'Главная')
})

test('plural picks the form by number and ignores a broken override', () => {
  setTexts({})
  assert.deepEqual([1, 2, 5, 11, 21].map(n => plural('app.home.streak_days', n)),
    ['день подряд', 'дня подряд', 'дней подряд', 'дней подряд', 'день подряд'])
  setTexts({ 'app.home.streak_days': 'только одна форма' })
  assert.equal(plural('app.home.streak_days', 2), 'дня подряд')
  setTexts({})
})

test('parts keep markup fragments in place', () => {
  setTexts({})
  const goal = { node: 6 }
  assert.deepEqual(parts('app.tasks.goal_label', { goal }), ['Цель ', goal])
})

test('texts embedded in the page are read; a broken block gives nothing', () => {
  const root = content => ({ getElementById: () => ({ textContent: content }) })
  assert.deepEqual(embeddedTexts(root('{"app.nav.home":"\\u003c/script>"}')), { 'app.nav.home': '</script>' })
  assert.deepEqual(embeddedTexts(root('{')), {})
  assert.deepEqual(embeddedTexts({ getElementById: () => null }), {})
})

/** Русские строки, оставленные в коде осознанно: aria-подписи, дни недели, города, сложность, единицы, приём пищи. */
const allowed = {
  'format.ts': ['Разминка', 'Рабочий вес', 'Тяжело', 'Зверски', 'Нереально', 'Калининград', 'Москва', 'Самара',
    'Екатеринбург', 'Омск', 'Новосибирск', 'Красноярск', 'Иркутск', 'Якутск', 'Владивосток', 'Магадан', 'Камчатка'],
  'views/legacy.tsx': ['Пн', 'Понедельник', 'Вт', 'Вторник', 'Ср', 'Среда', 'Чт', 'Четверг', 'Пт', 'Пятница', 'Сб',
    'Суббота', 'Вс', 'Воскресенье', 'Календарь'],
  'views/settings.tsx': ['Когда получать чек-лист', 'На 15 минут раньше', 'На 15 минут позже', 'Часы', 'Минуты',
    'Подтвердить часовой пояс ${}', '${} — ${}', 'Стартовый номер с целью', 'Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'],
  'views/stats.tsx': ['нуля', 'одной', 'двух', 'трёх', 'четырёх', 'пяти', 'станет', 'из', 'Купить заморозку', 'нед.'],
  'views/tasks.tsx': ['нед.'],
  'views/heroes.tsx': ['Эта неделя', 'Изучено ${} из ${}', 'Книги скоро появятся'],
  'views/diary.tsx': ['Выбор дня', 'Предыдущий день с записями', 'Более ранних записей нет', 'Следующий день',
    'Более поздних записей нет', 'не загрузилось, повторить', ', и ещё ${}', 'открыть', 'Фото ${} из ${}',
    'Приём не выбран', 'Закрыть', 'Предыдущее фото', 'Следующее фото', '${}: не загрузилось, повторить', '${}${}: открыть'],
  'views/parts.tsx': ['Прогресс настройки', '${} из ${}'],
  'main.tsx': ['Обновить', 'Сохраняем…', 'Обновляем…'],
  'AppNav.tsx': ['Другие разделы', 'Основные разделы'],
  'api.ts': ['Недопустимый адрес фото.', 'Фото не загрузилось.'],
  'photos.ts': [],
}

test('no visible Russian strings are left in the code outside the list', () => {
  const src = new URL('../src/', import.meta.url)
  const files = readdirSync(src, { recursive: true }).filter(name => /\.tsx?$/.test(name))
  const found = []
  for (const name of files) {
    // dev.ts — только режим разработки; preview.tsx без своих подписей, кроме служебной ошибки без сети.
    if (name === 'dev.ts' || name === 'preview.tsx' || name === 'views/context.ts') continue
    const code = readFileSync(new URL(name, src), 'utf8')
      .replace(/\/\*[\s\S]*?\*\//g, ' ')
      .replace(/(^|[^:'"`])\/\/.*$/gm, '$1')
      .replace(/\$\{[^{}]*(\{[^{}]*\}[^{}]*)*\}/g, '${}')
    // Литералы в кавычках и текст между тегами JSX.
    for (const [, single, double, template, jsx] of code.matchAll(/'([^'\n]*)'|"([^"\n]*)"|`([^`]*)`|>([^<>{}'"`=]*)[<{]/g)) {
      const value = (single ?? double ?? template ?? jsx ?? '').trim()
      if (/[А-Яа-яЁё]/.test(value) && !allowed[name]?.includes(value)) found.push(`${name}: ${value}`)
    }
  }
  assert.deepEqual(found, [])
})
