import { mkdirSync, rmSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { tmpdir } from 'node:os'

// Start every run from an empty throw-away data folder. Refuses to touch anything outside the temp directory.
export default function globalSetup() {
  const dir = resolve(join(tmpdir(), 'aether-e2e-data'))
  if (!dir.startsWith(resolve(tmpdir()))) throw new Error(`Refusing to reset ${dir}`)
  rmSync(dir, { recursive: true, force: true })
  mkdirSync(dir, { recursive: true })
  const gen = resolve(join(tmpdir(), 'aether-e2e-data-gen'))
  rmSync(gen, { recursive: true, force: true })
  mkdirSync(gen, { recursive: true })
}
