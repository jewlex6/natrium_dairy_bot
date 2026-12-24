import assert from 'node:assert/strict'
import test from 'node:test'
import { createHabitsApi, HabitsError, httpsLink, readRoute } from '../src/api.ts'
import { initialFieldValue } from '../src/fields.ts'
import { createPhotoStore } from '../src/photos.ts'
import { mainLinks, moreLinks, routeUrl, sameRoute, screenRoute } from '../src/navigation.ts'
import { bindBackButton } from '../src/telegram.ts'

const signal = () => new AbortController().signal
const screen = { page: 'onboarding', title: 'Начнём', cards: [] }

test('reads all supported routes, defaults to home and preserves an opaque target', () => {
  const base = 'https://example.test/'
  for (const page of ['home', 'tasks', 'settings', 'stats', 'path', 'achievements', 'library', 'onboarding', 'diary']) {
    assert.equal(readRoute(new URL(`?page=${page}`, base)).page, page)
  }
  assert.deepEqual(readRoute(new URL(base)), { page: 'home' })
  assert.deepEqual(readRoute(new URL('?page=other&target=discard', base)), { page: 'home' })
  assert.deepEqual(readRoute(new URL('?page=tasks&target=a%26b%2B%2F', base)), { page: 'tasks', target: 'a&b+/' })
})

test('builds subsequent URLs without disturbing Telegram launch parameters', () => {
  const base = new URL('https://example.test/?launch=1&page=library&target=old#tgWebAppData=x')
  const next = routeUrl({ page: 'settings', target: '' }, base)
  assert.equal(next.searchParams.get('launch'), '1')
  assert.equal(next.hash, '#tgWebAppData=x')
  assert.ok(sameRoute(readRoute(next), { page: 'settings', target: '' }))
  assert.equal(routeUrl({ page: 'home' }, next).searchParams.has('target'), false)
})

test('uses the page chosen by the server for forced onboarding and completion', () => {
  assert.deepEqual(screenRoute({ page: 'library', target: 'item' }, 'onboarding'), { page: 'onboarding' })
  assert.deepEqual(screenRoute({ page: 'onboarding' }, 'home'), { page: 'home' })
  assert.deepEqual(screenRoute({ page: 'library', target: 'item' }, 'library'), { page: 'library', target: 'item' })
})

test('reads the screen using Telegram authorization and opaque query parameters', async () => {
  const api = createHabitsApi('telegram-data-box', async (path, init) => {
    const url = new URL(path, 'https://example.test/')
    assert.equal(url.pathname, '/api/habits')
    assert.equal(url.searchParams.get('page'), 'library')
    assert.equal(url.searchParams.get('target'), 'a&#+/ привет')
    assert.equal(init.method, 'GET')
    assert.equal(init.headers.get('Authorization'), 'tma telegram-data-box')
    assert.equal(init.body, undefined)
    assert.equal(init.cache, 'no-store')
    return Response.json(screen)
  })
  assert.deepEqual(await api.get({ page: 'library', target: 'a&#+/ привет' }, signal()), screen)
})

test('posts only the opaque command and optional string value', async () => {
  const commands = []
  const api = createHabitsApi('data', async (path, init) => {
    assert.equal(path, '/api/habits')
    assert.equal(init.method, 'POST')
    assert.equal(init.headers.get('Content-Type'), 'application/json')
    commands.push(JSON.parse(init.body))
    return Response.json(screen)
  })
  await api.post('private/command?+', undefined, signal())
  await api.post('save', '  ', signal())
  await api.post('clear', '', signal())
  assert.deepEqual(commands, [{ action: 'private/command?+' }, { action: 'save', value: '  ' }, { action: 'clear', value: '' }])
})

test('returns HTTP detail and handles network or invalid successful responses', async () => {
  const route = { page: 'home' }
  const rejected = createHabitsApi('data', async () => Response.json({ detail: 'Проверьте время' }, { status: 422 }))
  await assert.rejects(rejected.get(route, signal()), { message: 'Проверьте время', status: 422 })
  const malformed = createHabitsApi('data', async () => Response.json({ page: 'home' }))
  await assert.rejects(malformed.get(route, signal()), HabitsError)
  const offline = createHabitsApi('data', async () => { throw new TypeError('offline') })
  await assert.rejects(offline.get(route, signal()), { status: 0 })
})

test('aborts a superseded request', async () => {
  const controller = new AbortController()
  const api = createHabitsApi('data', async (_path, init) => new Promise((_resolve, reject) => {
    init.signal.addEventListener('abort', () => reject(init.signal.reason), { once: true })
  }))
  const pending = api.get({ page: 'home' }, controller.signal)
  controller.abort()
  await assert.rejects(pending, { status: 0 })
})

test('only offers absolute HTTPS links', () => {
  assert.equal(httpsLink('https://example.test/path'), 'https://example.test/path')
  for (const value of ['/local', '//example.test', 'http://example.test', 'javascript:alert(1)', 'tg://resolve?domain=bot']) {
    assert.equal(httpsLink(value), undefined)
  }
})

test('suggests a browser timezone only for an empty timezone field', () => {
  const field = { type: 'timezone', action: 'save', label: 'Часовой пояс', submit: 'Сохранить' }
  const timezone = () => 'Asia/Kathmandu'
  assert.equal(initialFieldValue(field, timezone), 'Asia/Kathmandu')
  assert.equal(initialFieldValue({ ...field, value: 'UTC' }, timezone), 'UTC')
  assert.equal(initialFieldValue({ ...field, type: 'text' }, timezone), '')
  assert.equal(initialFieldValue(field, () => { throw new Error('no timezone') }), '')
})

test('binds the Telegram back handler and cleans it up when the route changes', () => {
  const calls = []
  const back = () => calls.push('back')
  const dispose = bindBackButton({
    onClick(listener) { assert.equal(listener, back); calls.push('bind'); listener() },
    offClick(listener) { assert.equal(listener, back); calls.push('unbind') },
    show() { calls.push('show') },
    hide() { calls.push('hide') },
  }, back)
  dispose()
  assert.deepEqual(calls, ['bind', 'back', 'show', 'unbind', 'hide'])
  assert.doesNotThrow(() => bindBackButton(undefined, back)())
})

function backgroundHarness({ posts, gets = [] }) {
  const state = { screen: posts.start, route: 'library', applied: [], sent: [], fetched: 0 }
  const queue = [...posts.responses]
  const refetch = [...gets]
  return {
    state,
    deps: {
      post: async token => {
        state.sent.push(token)
        const next = queue.shift()
        if (next instanceof Error) throw next
        return next
      },
      refetch: async () => { state.fetched++; return refetch.shift() },
      screen: () => state.screen,
      route: () => state.route,
      apply: screen => { state.applied.push(screen); state.screen = screen },
    },
  }
}

const material = token => ({ page: 'library', title: 'x', cards: [{ view: { type: 'material', study: { label: 'Изучить', action: token } } }] })

test('background study applies the POST response without another read', async () => {
  const { createBackgroundPosts } = await import('../src/background.ts')
  const next = material('t2')
  const { state, deps } = backgroundHarness({ posts: { start: material('t1'), responses: [next] } })
  const background = createBackgroundPosts(deps)
  await background.enqueue('t1')
  assert.deepEqual(state.sent, ['t1'])
  assert.deepEqual(state.applied, [next])
  assert.equal(state.fetched, 0)
  assert.equal(background.busy, false)
})

test('queued background study takes its token from the screen returned by the previous POST', async () => {
  const { createBackgroundPosts } = await import('../src/background.ts')
  const first = { page: 'library', title: 'x', cards: [material('a2').cards[0], material('b2').cards[0]] }
  const second = { page: 'library', title: 'x', cards: [material('a3').cards[0], material('b3').cards[0]] }
  const start = { page: 'library', title: 'x', cards: [material('a1').cards[0], material('b1').cards[0]] }
  const { state, deps } = backgroundHarness({ posts: { start, responses: [first, second] } })
  const background = createBackgroundPosts(deps)
  const one = background.enqueue('a1')
  const two = background.enqueue('b1')
  assert.equal(background.busy, true)
  await Promise.all([one, two])
  assert.deepEqual(state.sent, ['a1', 'b2'])
  assert.equal(state.screen, second)
})

test('background study rereads the screen when the POST gets no answer', async () => {
  const { createBackgroundPosts } = await import('../src/background.ts')
  const fresh = material('t9')
  const { state, deps } = backgroundHarness({
    posts: { start: material('t1'), responses: [new Error('offline')] }, gets: [fresh],
  })
  await createBackgroundPosts(deps).enqueue('t1')
  assert.equal(state.fetched, 1)
  assert.deepEqual(state.applied, [fresh])
})

test('background study does not paint its answer over another route', async () => {
  const { createBackgroundPosts } = await import('../src/background.ts')
  const stale = material('t2')
  const fresh = { page: 'tasks', title: 'y', cards: [] }
  const { state, deps } = backgroundHarness({ posts: { start: material('t1'), responses: [stale] }, gets: [fresh] })
  const background = createBackgroundPosts({
    ...deps,
    post: async token => { state.route = 'tasks'; return deps.post(token) },
  })
  await background.enqueue('t1')
  assert.deepEqual(state.applied, [fresh])
})

test('routes to the diary and keeps the day in target', () => {
  assert.deepEqual(readRoute(new URL('https://example.test/?page=diary&target=2026-12-21')), { page: 'diary', target: '2026-12-21' })
  assert.deepEqual(mainLinks.map(link => link.page), ['home', 'tasks', 'diary', 'path', 'stats'])
  assert.ok(!moreLinks.some(link => link.page === 'diary'))
})

test('loads a diary photo with Telegram authorization', async () => {
  const api = createHabitsApi('data', async (path, init) => {
    assert.equal(path, '/api/diary/photo/15/0')
    assert.equal(init.headers.get('Authorization'), 'tma data')
    assert.equal(init.redirect, 'error')
    return new Response('jpeg')
  })
  assert.equal(await (await api.photo('/api/diary/photo/15/0', signal())).text(), 'jpeg')
  const missing = createHabitsApi('data', async () => new Response('', { status: 404 }))
  await assert.rejects(missing.photo('/api/diary/photo/15/0', signal()), { status: 404 })
})

test('photo() never sends authorization to other addresses', async () => {
  let sent = 0
  const api = createHabitsApi('data', async () => { sent++; return new Response('x') })
  for (const src of [
    'https://evil.test/api/diary/photo/1/0', '//evil.test/api/diary/photo/1/0', '/api/habits',
    '/api/diary/photo/1', '/api/diary/photo/1/0?x=1', '/api/diary/photo/1/0/..', '/api/diary/photo/a/0',
    '/api/diary/photo/-1/0', '/api/diary/photo/1/0\n',
  ]) await assert.rejects(api.photo(src, signal()), HabitsError, src)
  assert.equal(sent, 0)
})

test('photo store limits parallel loads, caches blobs and retries failures', async () => {
  const pending = new Map()
  let calls = 0
  const store = createPhotoStore(src => new Promise((resolve, reject) => { calls++; pending.set(src, { resolve, reject }) }), 4)
  const off = ['a', 'b', 'c', 'd', 'e', 'f'].map(src => store.subscribe(src, () => {}))
  assert.equal(calls, 4)
  off[5]() // ещё в очереди: не нужен — не грузим
  const blob = new Blob(['x'])
  pending.get('a').resolve(blob)
  pending.get('b').reject(new Error('502'))
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(calls, 5)
  assert.equal(pending.has('f'), false)
  assert.equal(store.read('a').blob, blob)
  assert.equal(store.read('b').failed, true)
  off[0]()
  store.subscribe('a', () => {})
  assert.equal(calls, 5)
  store.retry('b')
  assert.equal(store.read('b'), undefined)
})
