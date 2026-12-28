import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { defineConfig, type Plugin } from 'vite'

/** Только `vite dev`: отдаёт `/__fixtures/<имя>.json` из docs/design/redesign/fixtures или miniapp/dev-fixtures. */
function devFixtures(): Plugin {
  const roots = [resolve(import.meta.dirname, '../docs/design/redesign/fixtures'), resolve(import.meta.dirname, 'dev-fixtures')]
  return {
    name: 'natrium-dev-fixtures',
    apply: 'serve',
    configureServer(server) {
      server.middlewares.use('/__fixtures', (request, response, next) => {
        const name = /^\/([\w-]{1,64})\.json$/.exec(request.url?.split('?')[0] ?? '')?.[1]
        const file = name && roots.map(root => resolve(root, `${name}.json`)).find(existsSync)
        if (!file) return next()
        response.setHeader('Content-Type', 'application/json; charset=utf-8')
        response.setHeader('Cache-Control', 'no-store')
        response.end(readFileSync(file))
      })
    },
  }
}

export default defineConfig({
  base: './',
  plugins: [devFixtures()],
  build: {
    modulePreload: false,
    // Старые WebView Telegram: iOS 15.0 и Chrome 87. CSS понижается под те же версии.
    target: ['chrome87', 'edge88', 'firefox78', 'safari15', 'ios15'],
    // preview.html — экран для редактора уровня в админке; Mini App открывает только index.html.
    rolldownOptions: {
      input: [resolve(import.meta.dirname, 'index.html'), resolve(import.meta.dirname, 'preview.html')],
    },
  },
  server: {
    proxy: { '/api/habits': 'http://127.0.0.1:5175', '/api/diary': 'http://127.0.0.1:5175' },
  },
})
