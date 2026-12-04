import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from 'react'

export type NoticeTone = 'info' | 'success' | 'error'
interface Notice {
  id: number
  tone: NoticeTone
  message: string
}

const NoticeContext = createContext<((tone: NoticeTone, message: string) => void) | null>(null)

/** Small, auto-dismissing messages in the corner (also announced to screen readers). */
export function NoticeProvider({ children }: { children: ReactNode }) {
  const [notices, setNotices] = useState<Notice[]>([])
  const next = useRef(1)

  const push = useCallback((tone: NoticeTone, message: string) => {
    const id = next.current++
    setNotices((current) => [...current, { id, tone, message }].slice(-4))
    window.setTimeout(() => setNotices((current) => current.filter((item) => item.id !== id)), tone === 'error' ? 8000 : 4500)
  }, [])

  const value = useMemo(() => push, [push])

  return (
    <NoticeContext.Provider value={value}>
      {children}
      <div className="notices" role="status" aria-live="polite">
        {notices.map((notice) => (
          <div key={notice.id} className={`notice notice-${notice.tone}`}>
            {notice.message}
          </div>
        ))}
      </div>
    </NoticeContext.Provider>
  )
}

export function useNotice(): (tone: NoticeTone, message: string) => void {
  const value = useContext(NoticeContext)
  if (!value) throw new Error('useNotice needs a NoticeProvider')
  return value
}
