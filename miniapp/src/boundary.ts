import { Component, type ReactNode } from 'react'

type Props = {
  /** Что показать вместо упавших детей. */
  fallback: ReactNode
  /** Изменилось любое значение — пробуем нарисовать детей снова. */
  resetKeys?: readonly unknown[]
  children?: ReactNode
}

/** Граница ошибок: исключение при рендере не размонтирует всё приложение. */
export class ErrorBoundary extends Component<Props, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  componentDidUpdate(previous: Props, state: { failed: boolean }) {
    // Только если ошибка уже была показана: иначе новый экран, который сам её вызвал, сбрасывал бы границу зря.
    if (!state.failed || !this.state.failed) return
    const before = previous.resetKeys ?? []
    const now = this.props.resetKeys ?? []
    if (before.length !== now.length || now.some((key, i) => !Object.is(key, before[i]))) this.setState({ failed: false })
  }

  render() {
    return this.state.failed ? this.props.fallback : this.props.children
  }
}
