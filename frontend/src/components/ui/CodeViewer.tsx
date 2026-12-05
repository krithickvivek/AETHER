import { Check, Copy } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { Button } from './Button'

interface Props {
  path: string
  language: string | null
  content: string
  meta?: ReactNode
}

/** Read-only code with line numbers. The text is rendered as text (never as HTML). */
export function CodeViewer({ path, language, content, meta }: Props) {
  const [copied, setCopied] = useState(false)
  const lines = content.split('\n')
  if (lines.length > 1 && lines[lines.length - 1] === '') lines.pop()

  async function copy() {
    try {
      await navigator.clipboard.writeText(content)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    } catch {
      /* clipboard unavailable: nothing to do */
    }
  }

  return (
    <div className="code">
      <div className="code-head">
        <div className="row" style={{ minWidth: 0 }}>
          <span className="mono" style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{path}</span>
          {language ? <span className="tag">{language}</span> : null}
          {meta}
        </div>
        <Button size="sm" variant="ghost" icon={copied ? <Check size={13} /> : <Copy size={13} />} onClick={copy}>
          {copied ? 'Copied' : 'Copy'}
        </Button>
      </div>
      <div className="code-body" tabIndex={0} aria-label={`Contents of ${path}`}>
        {lines.map((line, index) => (
          <div className="code-line" key={index}>
            <span className="code-num" aria-hidden="true">{index + 1}</span>
            <span className="code-text">{line || ' '}</span>
          </div>
        ))}
      </div>
    </div>
  )
}
