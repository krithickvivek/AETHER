import { RefreshCw } from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { keys, useConfig, useHealth, useOllamaStatus } from '../../api/hooks'
import { Button } from '../../components/ui/Button'
import { PageHead, Panel } from '../../components/ui/Page'
import { Banner, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { StatusChip } from '../../components/ui/Status'

export function SettingsPage() {
  const health = useHealth()
  const config = useConfig()
  const ollama = useOllamaStatus(true)
  const client = useQueryClient()

  return (
    <div className="stack" style={{ gap: 28 }}>
      <PageHead title="Settings" subtitle="What the API reports about itself and its configuration. These values are read-only here: they are set by environment variables and startup options." />

      <div className="grid-2">
        <Panel title="API">
          {health.isPending ? <LoadingBlock rows={3} /> : health.isError ? <ErrorBanner error={health.error} onRetry={() => void health.refetch()} /> : (
            <dl className="kv">
              <dt>Status</dt><dd><StatusChip status="done" label="Connected" /></dd>
              <dt>API version</dt><dd className="mono">{health.data.api_version}</dd>
              <dt>Data schema</dt><dd className="mono">{health.data.schema_version}</dd>
              <dt>Mode</dt><dd>{health.data.writes_enabled ? 'Writes enabled' : 'Read-only (started with --read-only)'}</dd>
              <dt>Instance</dt><dd className="mono">{health.data.instance_id}</dd>
            </dl>
          )}
        </Panel>

        <Panel title="Local AI planner" actions={<Button size="sm" variant="ghost" icon={<RefreshCw size={13} />} loading={ollama.isFetching} onClick={() => void client.invalidateQueries({ queryKey: keys.ollama })}>Check again</Button>}>
          {ollama.isPending ? <LoadingBlock rows={2} /> : ollama.isError ? <ErrorBanner error={ollama.error} /> : (
            <div className="stack" style={{ gap: 12 }}>
              <div className="row"><StatusChip status={ollama.data.ready ? 'done' : 'waiting'} label={ollama.data.ready ? 'Ready' : 'Not ready'} /><span className="mono">{ollama.data.model}</span></div>
              <p className="muted">{ollama.data.message}</p>
              <p className="faint">The model runs on this computer through Ollama. AETHER only contacts localhost, and falls back to the rule-based planner when the model is unavailable.</p>
            </div>
          )}
        </Panel>
      </div>

      <Panel title="Configuration" flush>
        {config.isPending ? <LoadingBlock rows={5} /> : config.isError ? <div style={{ padding: 20 }}><ErrorBanner error={config.error} onRetry={() => void config.refetch()} /></div> : (
          <div className="divided">
            {config.data.warnings.length > 0 ? (
              <div className="stack" style={{ padding: 20 }}>
                {config.data.warnings.map((warning) => <Banner key={warning.code} tone="warn" title={warning.code.replace(/_/g, ' ') + '.'}>{warning.message}</Banner>)}
              </div>
            ) : null}
            <div style={{ padding: 20 }}>
              <dl className="kv">
                <dt>Planners</dt>
                <dd className="row">
                  {config.data.planners.map((planner) => (
                    <span key={planner.key} className={`tag${planner.key === config.data.default_planner ? ' tag-accent' : ''}`}>
                      {planner.label}{planner.key === config.data.default_planner ? ' · default' : ''}
                    </span>
                  ))}
                </dd>
                <dt>Model</dt><dd className="mono">{config.data.model}</dd>
                <dt>Requirement limit</dt><dd>{config.data.limits.requirement_max_chars.toLocaleString()} characters</dd>
                <dt>History keeps</dt><dd>the newest {config.data.limits.history_max_entries} plans</dd>
                <dt>Runs folder</dt><dd className="mono">{config.data.locations.runs ?? 'not usable'}</dd>
                <dt>History file</dt><dd className="mono">{config.data.locations.history}</dd>
              </dl>
            </div>
            <div className="faint" style={{ padding: '12px 20px' }}>
              Change these with the AETHER_PLANNER, AETHER_RUNS_DIR and AETHER_HISTORY_FILE environment variables, then restart the API. No keys or secrets are used or shown.
            </div>
          </div>
        )}
      </Panel>

      <Panel title="This interface">
        <dl className="kv">
          <dt>Talks to</dt><dd className="mono">/api/v1 (forwarded to the local AETHER API)</dd>
          <dt>Stores in the browser</dt><dd>Only the ids of jobs started in this tab (session storage). No plans, files or keys.</dd>
        </dl>
      </Panel>
    </div>
  )
}
