import type { ReactNode } from 'react'

export function PageHead({ title, subtitle, actions }: { title: string; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <header className="page-head">
      <div>
        <h1>{title}</h1>
        {subtitle ? <p>{subtitle}</p> : null}
      </div>
      {actions ? <div className="page-actions">{actions}</div> : null}
    </header>
  )
}

export function Panel({ title, actions, children, flush = false }: { title?: string; actions?: ReactNode; children: ReactNode; flush?: boolean }) {
  return (
    <section className="panel" aria-label={title}>
      {title ? (
        <div className="panel-head">
          <span className="label">{title}</span>
          {actions}
        </div>
      ) : null}
      <div className={flush ? undefined : 'panel-pad'}>{children}</div>
    </section>
  )
}
