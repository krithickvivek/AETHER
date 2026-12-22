import { RefreshCw } from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { ApiError } from '../../api/client'
import { keys, useConfig, useHealth, useModels, useOllamaStatus, useSetVerification, useVerification } from '../../api/hooks'
import { Button } from '../../components/ui/Button'
import { PageHead, Panel } from '../../components/ui/Page'
import { Banner, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { StatusChip } from '../../components/ui/Status'
import { THEME_OPTIONS, useTheme } from '../../lib/theme'

const SOURCE_TEXT = {
  environment: 'Set by the AETHER_VERIFICATION environment variable.',
  saved: 'Saved from this page.',
  default: 'Not set: the default (off) applies.',
} as const

function VerificationSetting() {
  const setting = useVerification()
  const save = useSetVerification()
  if (setting.isPending) return <LoadingBlock rows={3} />
  if (setting.isError) return <ErrorBanner error={setting.error} onRetry={() => void setting.refetch()} />
  const data = setting.data
  const choose = (value: typeof data.value) => { if (data.writable && value !== data.value) save.mutate(value) }
  return (
    <div className="stack" style={{ gap: 12 }}>
      <div role="radiogroup" aria-label="Verification" className="segmented">
        {data.choices.map((choice) => (
          <button key={choice.key} type="button" role="radio" aria-checked={data.value === choice.key} aria-pressed={data.value === choice.key}
            disabled={!data.writable || save.isPending} onClick={() => choose(choice.key)}>{choice.label}</button>
        ))}
      </div>
      <ul className="stack" style={{ gap: 6, listStyle: 'none', padding: 0, margin: 0 }}>
        {data.choices.map((choice) => (
          <li key={choice.key} className={data.value === choice.key ? '' : 'muted'}>
            <strong>{choice.label}.</strong> {choice.description}
            {choice.caveat && data.value === choice.key ? <span className="faint"> {choice.caveat}</span> : null}
          </li>
        ))}
      </ul>
      <p className="muted">
        Now: <strong>{data.choices.find((c) => c.key === data.value)?.label}</strong>. {SOURCE_TEXT[data.source]}{' '}
        A change applies to builds that start after it; a build already running keeps the mode it started with.
      </p>
      {data.pinned ? (
        <Banner tone="warn" title="Pinned by the environment.">
          AETHER_VERIFICATION is set to <span className="mono">{data.environment_value}</span>, so it decides and this control is locked.
          {data.saved_value ? ` A saved value (${data.saved_value}) is kept and applies if you unset the variable and restart the API.` : ' Unset it and restart the API to use this setting.'}
        </Banner>
      ) : !data.writable ? <Banner tone="warn" title="Read-only.">The API was started read-only, so this cannot be changed here.</Banner> : null}
      {data.problem ? <Banner tone="warn" title="A stored value was ignored.">{data.problem}</Banner> : null}
      <div className="row">
        <StatusChip status={data.sandbox.usable ? 'done' : 'waiting'} label={data.sandbox.usable ? `Sandbox ready (${data.sandbox.engine})` : 'No sandbox'} />
        <span className="faint">{data.sandbox.usable ? 'Tests run in a container.' : data.sandbox.reason}</span>
      </div>
      {save.isError ? <ErrorBanner error={save.error instanceof ApiError ? save.error : new ApiError(0, 'unknown', 'The setting could not be saved.')} /> : null}
    </div>
  )
}

export function SettingsPage() {
  const health = useHealth()
  const config = useConfig()
  const ollama = useOllamaStatus(true)
  const models = useModels(true)
  const client = useQueryClient()
  const theme = useTheme()

  return (
    <div className="stack" style={{ gap: 28 }}>
      <PageHead title="Settings" subtitle="What the API reports about itself and its configuration. Most values are read-only here and come from environment variables and startup options; verification can be changed below." />

      <Panel title="Appearance">
        <div className="stack" style={{ gap: 12 }}>
          <div role="group" aria-label="Theme" className="segmented">
            {THEME_OPTIONS.map((option) => (
              <button key={option.value} type="button" aria-pressed={theme.preference === option.value}
                onClick={() => theme.setPreference(option.value)}>{option.label}</button>
            ))}
          </div>
          <p className="muted">
            {theme.preference === 'system' ? `Following your operating system: currently ${theme.resolved}.` : `Always ${theme.preference}.`}{' '}
            The choice is saved in this browser and applied immediately.
          </p>
        </div>
      </Panel>

      <Panel title="Verification">
        <VerificationSetting />
      </Panel>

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

      <Panel title="Models by role" flush actions={<Button size="sm" variant="ghost" icon={<RefreshCw size={13} />} loading={models.isFetching} onClick={() => void client.invalidateQueries({ queryKey: keys.models })}>Check again</Button>}>
        {models.isPending ? <LoadingBlock rows={3} /> : models.isError ? <div style={{ padding: '16px 0' }}><ErrorBanner error={models.error} /></div> : (
          <div className="stack" style={{ gap: 0 }}>
            <div className="stack" style={{ padding: '16px 20px', margin: '0 -20px', gap: 8 }}>
              <div className="row">
                <StatusChip status={models.data.code_ready ? 'done' : 'waiting'} label={models.data.code_ready ? 'Code model ready' : 'Code model not ready'} />
                <span className="muted">{models.data.code_message}</span>
              </div>
              <span className="faint">
                {models.data.ollama_reachable ? 'Ollama is running.' : 'Ollama could not be reached.'}{' '}
                {models.data.free_ram_gb !== null ? `${models.data.free_ram_gb} GB of memory is free.` : 'Free memory could not be read.'}{' '}
                Each role has its own list of allowed models. Nothing is downloaded by AETHER; download a model yourself with <span className="mono">ollama pull</span>.
              </span>
              {models.data.config_error ? <Banner tone="warn" title="A model setting is invalid.">{models.data.config_error}</Banner> : null}
            </div>
            <div className="table-scroll">
              <table className="table table-stack" aria-label="Registered models">
                <thead><tr><th>Role</th><th>Model</th><th>Status</th><th>Downloaded</th><th className="num">Context</th><th className="num">RAM needed</th><th>License</th></tr></thead>
                <tbody>
                  {models.data.models.map((model) => (
                    <tr key={`${model.role}:${model.tag}`}>
                      <td data-label="Role">{model.role}</td>
                      <td className="mono" data-label="Model">{model.tag}{model.in_use ? ' · in use' : ''}</td>
                      <td data-label="Status"><span className={`tag${model.status === 'baseline' ? ' tag-accent' : ''}`}>{model.status === 'candidate' ? 'candidate (not default)' : model.status}</span></td>
                      <td data-label="Downloaded">{model.installed === null ? 'unknown' : model.installed ? 'yes' : `no (${model.download_gb} GB)`}</td>
                      <td className="num" data-label="Context">{model.num_ctx.toLocaleString()}</td>
                      <td className="num" data-label="RAM needed">{model.min_free_ram_gb} GB</td>
                      <td className="muted" data-label="License" title={model.license_note}>{model.license_name}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="faint" style={{ padding: '12px 20px', margin: '0 -20px' }}>
              A candidate is registered so it can be evaluated, but it is never the default. Select one with AETHER_CODE_MODEL after it passes <span className="mono">scripts/eval_models.py</span>. See docs/MODEL_LICENSES.md for license terms.
            </div>
          </div>
        )}
      </Panel>

      <Panel title="Configuration" flush>
        {config.isPending ? <LoadingBlock rows={5} /> : config.isError ? <div style={{ padding: '16px 0' }}><ErrorBanner error={config.error} onRetry={() => void config.refetch()} /></div> : (
          <div className="divided">
            {config.data.warnings.length > 0 ? (
              <div className="stack" style={{ padding: '16px 0' }}>
                {config.data.warnings.map((warning) => <Banner key={warning.code} tone="warn" title={warning.code.replace(/_/g, ' ') + '.'}>{warning.message}</Banner>)}
              </div>
            ) : null}
            <div style={{ padding: '16px 0' }}>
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
            <div className="faint" style={{ padding: '12px 20px', margin: '0 -20px' }}>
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
