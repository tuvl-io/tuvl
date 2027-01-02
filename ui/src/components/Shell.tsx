import { Outlet, useLocation } from 'react-router-dom'
import { ErrorBoundary } from './ErrorBoundary'
import { Sidebar } from './Sidebar'
import { ValidationPanel } from './ValidationPanel'

export function Shell() {
  const { pathname } = useLocation()
  return (
    <div className="flex h-full bg-slate-950 text-slate-100 overflow-hidden">
      <Sidebar />
      <div className="flex flex-col flex-1 min-w-0">
        <main className="flex-1 overflow-auto">
          <ErrorBoundary title="This page could not be shown." resetKey={pathname}>
            <Outlet />
          </ErrorBoundary>
        </main>
      </div>
      <ValidationPanel />
    </div>
  )
}
