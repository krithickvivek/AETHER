// Runs the browser tests beside your own servers: other ports, a fake Ollama, a temporary data folder.
// Refuses to start if one of the test ports is busy. It never stops or restarts anything it did not start; afterwards it
// checks that whatever was listening on your own ports before the run still is.
import { spawn } from 'node:child_process'
import { createConnection } from 'node:net'

const TEST_PORTS = { API: 18765, UI: 15173, 'fake Ollama': 11555, 'generation API': 18766, 'generation UI': 15174 }
const OWN_PORTS = [8765, 5173, 11434]

const listening = (port) => new Promise((resolve) => {
  const socket = createConnection({ port, host: '127.0.0.1' })
  const done = (up) => { socket.destroy(); resolve(up) }
  socket.once('connect', () => done(true))
  socket.once('error', () => {
    const v6 = createConnection({ port, host: '::1' })
    v6.once('connect', () => { v6.destroy(); done(true) })
    v6.once('error', () => { v6.destroy(); done(false) })
  })
  socket.setTimeout(1500, () => done(false))
})

for (const [name, port] of Object.entries(TEST_PORTS)) {
  if (await listening(port)) { console.error(`Port ${port} (${name}) is already in use. Nothing was started.`); process.exit(2) }
}
const before = Object.fromEntries(await Promise.all(OWN_PORTS.map(async (p) => [p, await listening(p)])))
console.log('Your own servers before the run:', JSON.stringify(before))

const child = spawn('npx', ['playwright', 'test', ...process.argv.slice(2)], {
  stdio: 'inherit', shell: true, env: { ...process.env, AETHER_E2E_ISOLATED: '1' },
})
const code = await new Promise((resolve) => child.on('exit', (c) => resolve(c ?? 1)))

const after = Object.fromEntries(await Promise.all(OWN_PORTS.map(async (p) => [p, await listening(p)])))
console.log('Your own servers after the run: ', JSON.stringify(after))
const lost = OWN_PORTS.filter((p) => before[p] && !after[p])
if (lost.length) { console.error(`WARNING: nothing was listening on ${lost.join(', ')} after the run.`); process.exit(3) }
process.exit(code)
