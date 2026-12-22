// A scripted stand-in for Ollama, for browser tests only. It never loads a model and sends nothing anywhere.
// Usage: node fake-ollama.mjs <port>      Control: POST /__mode {"mode": "ok|broken_syntax|slow|down|hold|edit"}, GET /__stats
// hold: a long generation that never finishes on its own. It sends a first fragment and then waits until the CLIENT closes the connection;
//       stats.started / inflight / aborted show whether (and when) AETHER really hung up. edit: answers with one valid SEARCH/REPLACE edit block.
import { createServer } from 'node:http'

const port = Number(process.argv[2])
if (!Number.isInteger(port) || port < 1024 || port === 11434) {
  console.error('fake-ollama: give a port other than 11434 (that one belongs to a real Ollama)')
  process.exit(2)
}

const FILES = {
  'app/__init__.py': '',
  'app/core.py': 'class ExpenseTracker:\n    def __init__(self):\n        self.items = []\n\n    def add(self, description, amount):\n        if amount <= 0:\n            raise ValueError("amount must be positive")\n        self.items.append((description, amount))\n\n    def total(self):\n        return sum(amount for _, amount in self.items)\n',
  'main.py': 'from app.core import ExpenseTracker\n\n\ndef main():\n    tracker = ExpenseTracker()\n    tracker.add("coffee", 3)\n    print(tracker.total())\n\n\nif __name__ == "__main__":\n    main()\n',
  'tests/__init__.py': '',
  'tests/test_core.py': 'import unittest\nfrom app.core import ExpenseTracker\n\n\nclass TrackerTests(unittest.TestCase):\n    def test_total(self):\n        t = ExpenseTracker()\n        t.add("a", 2)\n        t.add("b", 3)\n        self.assertEqual(t.total(), 5)\n\n\nif __name__ == "__main__":\n    unittest.main()\n',
  'README.md': '# Expense tracker\n\nRun `python main.py`. Tests: `python -m unittest discover`.\n',
}
const ARCHITECTURE = {
  app_type: 'cli_app', summary: 'A small expense tracker with a core module and tests.', language: 'Python',
  stack: ['Python 3', 'unittest'], modules: ['app.core'], entities: [{ name: 'Expense', fields: ['description', 'amount'] }],
  endpoints: [], files: Object.keys(FILES).map((path) => ({ path, purpose: `Purpose of ${path}` })), dependencies: [],
  decisions: [{ topic: 'Storage', choice: 'In memory', reason: 'Keeps the example small' }],
}

let mode = 'ok'
const stats = { chat: 0, architecture: 0, files: 0, tags: 0, started: 0, inflight: 0, aborted: 0 }
const EDIT_ANSWER = 'FILE: shop/pricing.py\n<<<<<<< SEARCH\n    return total - total * percent / 100\n=======\n    return round(total - total * percent / 100, 2)\n>>>>>>> REPLACE\n'
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const json = (res, status, body) => { res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(body)) }
const readBody = (req) => new Promise((resolve) => { let data = ''; req.on('data', (c) => (data += c)); req.on('end', () => resolve(data)) })

createServer(async (req, res) => {
  const url = req.url ?? ''
  if (req.method === 'POST' && url === '/__mode') {
    mode = JSON.parse((await readBody(req)) || '{}').mode ?? 'ok'
    for (const key of Object.keys(stats)) stats[key] = 0
    return json(res, 200, { mode })
  }
  if (url === '/__stats') return json(res, 200, { mode, ...stats })
  if (url === '/api/version') return json(res, 200, { version: 'fake' })
  if (url === '/api/tags') {
    stats.tags += 1
    if (mode === 'down') return json(res, 503, { error: 'fake ollama is down' })
    return json(res, 200, { models: [{ name: 'llama3.2:1b' }] })
  }
  if (url === '/api/ps') return json(res, 200, { models: [{ name: 'llama3.2:1b' }] })
  if (req.method === 'POST' && url === '/api/chat') {
    stats.chat += 1
    if (mode === 'down') return json(res, 503, { error: 'fake ollama is down' })
    const payload = JSON.parse((await readBody(req)) || '{}')
    if (mode === 'hold') {
      stats.started += 1
      stats.inflight += 1
      res.writeHead(200, { 'Content-Type': 'application/x-ndjson' })
      res.write(JSON.stringify({ message: { role: 'assistant', content: 'FILE: ' }, done: false }) + '\n')
      await new Promise((resolve) => res.on('close', resolve)) // only the client hanging up ends this generation
      stats.inflight -= 1
      stats.aborted += 1
      return
    }
    const prompt = (payload.messages ?? []).map((m) => m.content).join('\n')
    let answer
    if (payload.format === 'json') {
      stats.architecture += 1
      answer = JSON.stringify(ARCHITECTURE)
    } else {
      stats.files += 1
      const path = /Write the file '([^']+)'/.exec(prompt)?.[1]
      const content = path && path in FILES ? FILES[path] : ''
      if (mode === 'edit') answer = EDIT_ANSWER
      else answer = '```python\n' + (mode === 'broken_syntax' ? 'def main(:\n    pass\n' : content) + '```'
      if (mode === 'slow') await sleep(8000)
    }
    res.writeHead(200, { 'Content-Type': 'application/x-ndjson' })
    res.write(JSON.stringify({ message: { role: 'assistant', content: answer }, done: false }) + '\n')
    res.end(JSON.stringify({ message: { role: 'assistant', content: '' }, done: true, done_reason: 'stop', eval_count: Math.ceil(answer.length / 4), eval_duration: 1e9, prompt_eval_count: 50 }) + '\n')
    return
  }
  json(res, 404, { error: 'not found' })
}).listen(port, '127.0.0.1', () => console.log(`fake ollama on 127.0.0.1:${port}`))
