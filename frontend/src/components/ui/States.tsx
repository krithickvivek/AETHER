import { AlertTriangle, CheckCircle2, Info, Inbox, RefreshCw, XCircle } from 'lucide-react'
import type { ReactNode } from 'react'
import { ApiError } from '../../api/client'
import { describeError } from '../../api/hooks'
import { Button } from './Button'

export function Skeleton({ height = 16, width = '100%' }: { height?: number; width?: number | string }) {
  return <div className="skeleton" style={{ height, width }} aria-hidden="true" />
}

export function LoadingBlock({ rows = 3, label = 'Loading' }: { rows?: number; label?: string }) {
  return (
    <div className="stack" style={{ padding: 20 }} role="status" aria-label={label}>
      {Array.from({ length: rows }, (_, index) => (
        <Skeleton key={index} height={index === 0 ? 20 : 14} width={index === 0 ? '55%' : `${92 - index * 12}%`} />
      ))}
    </div>
  )
}

export function EmptyState({ title, children, action, icon }: { title: string; children?: ReactNode; action?: ReactNode; icon?: ReactNode }) {
  return (
    <div className="empty">
      {icon ?? <Inbox size={26} aria-hidden="true" />}
      <h3>{title}</h3>
      {children ? <p>{children}</p> : null}
      {action}
    </div>
  )
}

type BannerTone = 'info' | 'warn' | 'error' | 'ok'
const BANNER_ICON = { info: Info, warn: AlertTriangle, error: XCircle, ok: CheckCircle2 }

export function Banner({ tone = 'info', title, children, action }: { tone?: BannerTone; title?: string; children?: ReactNode; action?: ReactNode }) {
  const Icon = BANNER_ICON[tone]
  return (
    <div className={`banner banner-${tone}`} role={tone === 'error' ? 'alert' : undefined}>
      <Icon size={16} aria-hidden="true" />
      <div style={{ flex: 1, minWidth: 0 }}>
        {title ? <strong>{title}</strong> : null}
        {title && children ? ' ' : null}
        {children}
      </div>
      {action}
    </div>
  )
}

/** A failed request, in plain words, with a retry. An unreachable API is called out as such. */
export function ErrorBanner({ error, onRetry, title }: { error: unknown; onRetry?: () => void; title?: string }) {
  const unreachable = error instanceof ApiError && error.unreachable
  return (
    <Banner
      tone="error"
      title={title ?? (unreachable ? 'Cannot reach the API.' : 'Something went wrong.')}
      action={
        onRetry ? (
          <Button size="sm" icon={<RefreshCw size={13} />} onClick={onRetry}>
            Retry
          </Button>
        ) : undefined
      }
    >
      {describeError(error)}
    </Banner>
  )
}
