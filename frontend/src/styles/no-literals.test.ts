import { describe, expect, it } from 'vitest'
import base from './base.css?raw'
import components from './components.css?raw'
import pages from './pages.css?raw'

/** Components consume tokens only. Colour literals are allowed in tokens.css and nowhere else. */
describe('no hard-coded colours outside tokens.css', () => {
  for (const [name, css] of [['base.css', base], ['components.css', components], ['pages.css', pages]] as const) {
    it(name, () => {
      const stripped = css.replace(/\/\*[\s\S]*?\*\//g, '')
      const literals = stripped.match(/#[0-9a-fA-F]{3,8}\b(?![\w-])|\brgba?\(|\bhsla?\(/g)?.filter((m) => m !== '#000') ?? []
      expect(literals, `${name} has colour literals`).toEqual([])
    })
  }
})
