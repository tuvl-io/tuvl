import { Component, type ErrorInfo, type ReactNode } from 'react'

interface Props {
  children: ReactNode
  title: string
  /** A new value draws the children again: another page, or the text the error came from. */
  resetKey?: unknown
  /** The way on from here; without it the person can try again or reload. */
  action?: { label: string; onClick: () => void }
}

interface State {
  failed: { message: string } | null
  key: unknown
}

const btn = 'px-2.5 py-1 rounded bg-slate-700 hover:bg-slate-600 text-xs text-slate-100'

/** Shows an error thrown while drawing `children` in their place; what is around them stays as it is. */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { failed: null, key: this.props.resetKey }

  static getDerivedStateFromError(error: unknown): Partial<State> {
    return { failed: { message: error instanceof Error ? error.message : String(error) } }
  }

  static getDerivedStateFromProps(props: Props, state: State): Partial<State> | null {
    return Object.is(props.resetKey, state.key) ? null : { failed: null, key: props.resetKey }
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error(this.props.title, error, info.componentStack)
  }

  render() {
    const { failed } = this.state
    const { children, title, action } = this.props
    if (!failed) return children
    return (
      <div role="alert" className="flex-1 min-w-0 p-6 text-sm space-y-2">
        <p className="text-slate-200">{title}</p>
        <p className="text-xs font-mono text-rose-400 break-words">{failed.message}</p>
        <div className="flex gap-2">
          {action ? (
            <button className={btn} onClick={action.onClick}>{action.label}</button>
          ) : (
            <>
              <button className={btn} onClick={() => this.setState({ failed: null })}>Try again</button>
              <button className={btn} onClick={() => window.location.reload()}>Reload</button>
            </>
          )}
        </div>
      </div>
    )
  }
}
