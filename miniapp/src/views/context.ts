import { createContext, useContext } from 'react'
import { httpsLink, type Action } from '../api'
import { createPhotoStore, type PhotoStore } from '../photos'

/** `stay` — переход внутри той же полки библиотеки: экран не перематывается и не гаснет. */
export type NavigateMode = 'push' | 'stay'

export type ViewEnv = {
  disabled: boolean
  page: string
  onAction: (action: string, value?: string) => Promise<boolean>
  onNavigate: (route: { page: string; target?: string }, mode?: NavigateMode) => void
  onExternal: (url: string) => void
  /** Закрыть Mini App: пользователь вернётся в чат с ботом. */
  onClose: () => void
  /** Фоновая отправка `study`: ошибка не показывается, экран не меняется. */
  onStudy: (action: string) => void
  studied: ReadonlySet<string>
  /** Фото дневника: загрузка с авторизацией и кэш. */
  photos: PhotoStore
}

export const ViewContext = createContext<ViewEnv>({
  disabled: false,
  page: 'home',
  onAction: async () => false,
  onNavigate: () => {},
  onExternal: () => {},
  onClose: () => {},
  onStudy: () => {},
  studied: new Set(),
  photos: createPhotoStore(() => Promise.reject(new Error('нет api'))),
})

export function useEnv() {
  return useContext(ViewContext)
}

export function useActivate() {
  const env = useEnv()
  return (item: Action, mode?: NavigateMode) => {
    if (item.action !== undefined) env.onAction(item.action)
    else if (item.page !== undefined) env.onNavigate({ page: item.page, target: item.target }, mode)
    else if (item.url !== undefined) env.onExternal(item.url)
  }
}

export function actionBlocked(item: Action | undefined, disabled: boolean) {
  return disabled || !item || (item.url !== undefined && !httpsLink(item.url))
}
