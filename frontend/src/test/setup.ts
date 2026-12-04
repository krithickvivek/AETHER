import '@testing-library/jest-dom/vitest'
import { cleanup, configure } from '@testing-library/react'
import { afterEach } from 'vitest'

// jsdom renders slowly on a busy machine; the default 1 s findBy timeout made correct tests flaky.
configure({ asyncUtilTimeout: 4000 })

afterEach(() => {
  cleanup()
  try { sessionStorage.clear() } catch { /* not available */ }
})

// jsdom does not implement the native <dialog> methods.
if (typeof HTMLDialogElement !== 'undefined') {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) { this.setAttribute('open', '') }
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) { this.removeAttribute('open'); this.dispatchEvent(new Event('close')) }
}
