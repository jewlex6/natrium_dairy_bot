import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import test from 'node:test'
import { createElement } from 'react'
import { createHabitsApi, HabitsError } from '../src/api.ts'
import { ErrorBoundary } from '../src/boundary.ts'
import { sendCommand } from '../src/commands.ts'
import { closeDialog, openDialog } from '../src/dialog.ts'
import { initialFieldValue } from '../src/fields.ts'
import { createPhotoStore } from '../src/photos.ts'
import { serverZone } from '../src/zones.ts'

const signal = () => new AbortController().signal
const screen = { page: 'settings', title: 'x', cards: [] }
const tick = () => new Promise(resolve => setImmediate(resolve))

test('error boundary shows the fallback and resets on a new route or screen', () => {
  const fallback = createElement('p', null, 'упало')
  const child = createElement('p', null, 'экран')
  const first = {}
  const boundary = new ErrorBoundary({ fallback, resetKeys: ['home', first], children: child })
  const changes = []
  boundary.setState = next => { changes.push(next); Object.assign(boundary.state, next) }
  assert.equal(boundary.render(), child)
  Object.assign(boundary.state, ErrorBoundary.getDerivedStateFromError(new Error('render')))
  assert.equal(boundary.render(), fallback)
  // Та же ошибка только что поймана: сбрасывать нечего, даже если экран при этом новый.
  boundary.componentDidUpdate({ resetKeys: ['home', {}] }, { failed: false })
  boundary.componentDidUpdate({ resetKeys: ['home', first] }, { failed: true })
  assert.deepEqual(changes, [])
  boundary.componentDidUpdate({ resetKeys: ['tasks', first] }, { failed: true })
  assert.equal(boundary.render(), child)
  boundary.state.failed = true
  boundary.componentDidUpdate({ resetKeys: ['home', {}] }, { failed: true })
  assert.equal(boundary.render(), child)
})

function api({ post, get }) {
  const calls = []
  return {
    calls,
    post: async action => { calls.push(`post ${action}`); if (post instanceof Error) throw post; return post },
    get: async () => { calls.push('get'); if (get instanceof Error) throw get; return get },
  }
}

test('409 on an action rereads the screen once and marks the action as not done', async () => {
  const fresh = { ...screen, title: 'новый' }
  const server = api({ post: new HabitsError(409, 'Экран изменился'), get: fresh })
  assert.deepEqual(await sendCommand(server, { page: 'settings' }, { action: 'a' }, signal()),
    { screen: fresh, stale: { message: undefined } })
  assert.deepEqual(server.calls, ['post a', 'get'])
  const own = api({ post: new HabitsError(409, 'Карточка недоступна', true), get: fresh })
  const sent = await sendCommand(own, { page: 'settings' }, { action: 'a' }, signal())
  assert.equal(sent.stale.message, 'Карточка недоступна')
})

test('a failed reread after 409 is an ordinary error, not an unknown result; other errors pass through', async () => {
  const server = api({ post: new HabitsError(409, 'x'), get: new HabitsError(0, 'нет связи') })
  await assert.rejects(sendCommand(server, { page: 'home' }, { action: 'a' }, signal()), { status: 0, rejected: true })
  assert.deepEqual(server.calls, ['post a', 'get'])
  for (const status of [0, 401, 422, 503]) {
    const other = api({ post: new HabitsError(status, 'x'), get: screen })
    await assert.rejects(sendCommand(other, { page: 'home' }, { action: 'a' }, signal()), error => error.status === status && !error.rejected)
    assert.deepEqual(other.calls, ['post a'])
  }
})

test('the explain flag of an error response reaches the client', async () => {
  const respond = body => createHabitsApi('data', async () => Response.json(body, { status: 409 }))
  await assert.rejects(respond({ detail: 'Свой текст', explain: true }).get({ page: 'home' }, signal()),
    { status: 409, explain: true, message: 'Свой текст' })
  await assert.rejects(respond({ detail: 'Общий' }).get({ page: 'home' }, signal()), { explain: false })
})

test('a phone zone is turned into the name the server accepts, or dropped', () => {
  const options = ['UTC', 'Europe/Kyiv', 'Asia/Kolkata']
  const aliases = { 'Europe/Kiev': 'Europe/Kyiv' }
  assert.equal(serverZone('Europe/Kiev', options, aliases), 'Europe/Kyiv')
  assert.equal(serverZone('Asia/Kolkata', options, aliases), 'Asia/Kolkata')
  assert.equal(serverZone('Mars/Olympus', options, aliases), undefined)
  assert.equal(serverZone('constructor', options, aliases), undefined)
  // Прежний сервер словаря не присылает: старое имя неизвестно, выбирают вручную.
  assert.equal(serverZone('Europe/Kiev', options), undefined)
  const field = { type: 'timezone', action: 'a', label: 'l', submit: 's', options }
  assert.equal(initialFieldValue(field, () => 'Europe/Kiev'), '')
  assert.equal(initialFieldValue(field, () => 'Asia/Kolkata'), 'Asia/Kolkata')
})

test('photo store keeps a limited number of hidden photos and never drops a shown one', async () => {
  const store = createPhotoStore(async src => new Blob([src]), 4, 2)
  const show = src => store.subscribe(src, () => {})
  show('shown')
  const off = ['a', 'b', 'c'].map(show)
  await tick()
  off[0]()
  off[1]()
  show('a')() // снова показали: теперь дольше всех не показывалось `b`
  off[2]()
  assert.equal(store.read('b'), undefined)
  assert.ok(store.read('a').blob)
  assert.ok(store.read('c').blob)
  assert.ok(store.read('shown').blob)
})

test('photos that arrive with nobody watching are limited too', async () => {
  const store = createPhotoStore(async () => new Blob(['x']), 4, 1)
  for (const src of ['a', 'b', 'c']) store.subscribe(src, () => {})()
  await tick()
  assert.equal(['a', 'b', 'c'].filter(src => store.read(src)).length, 1)
})

test('by default the photo store keeps only a few dozen hidden photos', async () => {
  const store = createPhotoStore(async () => new Blob(['x']))
  const all = Array.from({ length: 200 }, (_, index) => `photo-${index}`)
  for (const src of all) {
    const leave = store.subscribe(src, () => {})
    await tick()
    leave()
  }
  assert.equal(all.filter(src => store.read(src)).length, 40)
})

test('dialogs open and close without showModal', () => {
  const attributes = new Set()
  const events = []
  const node = {
    hasAttribute: name => attributes.has(name),
    setAttribute: name => attributes.add(name),
    removeAttribute: name => attributes.delete(name),
    classList: { add: name => events.push(name) },
    dispatchEvent: event => events.push(event.type),
  }
  openDialog(node)
  openDialog(node)
  assert.ok(attributes.has('open'))
  closeDialog(node)
  assert.ok(!attributes.has('open'))
  assert.deepEqual(events, ['dialog-fallback', 'close'])
})

test('progress bars never divide by zero', () => {
  const code = readFileSync(new URL('../src/views/heroes.tsx', import.meta.url), 'utf8')
  assert.match(code, /total > 0 \? \(safe \/ total\) \* 100 : 0/)
})

test('the build targets old WebViews and the code has no Object.hasOwn', () => {
  const config = readFileSync(new URL('../vite.config.ts', import.meta.url), 'utf8')
  assert.match(config, /target: \[[^\]]*'chrome87'[^\]]*'ios15'[^\]]*\]/)
  const src = new URL('../src/', import.meta.url)
  for (const name of readdirSync(src, { recursive: true }).filter(name => /\.tsx?$/.test(name))) {
    const code = readFileSync(new URL(name, src), 'utf8').replace(/\/\/.*$/gm, '')
    assert.doesNotMatch(code, /Object\.hasOwn\(/, name)
  }
})
