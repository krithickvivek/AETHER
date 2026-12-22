import { expect, test } from '@playwright/test'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { watch } from './helpers'

// Real browser, real API: add a real folder, then ask about it. The answer must come from the accepted snapshot, not from the folder.
test.describe.configure({ mode: 'serial' })

const FILES: Record<string, string> = {
  'requirements.txt': 'fastapi\n',
  'app/__init__.py': '"""Parcel tracking service."""\n',
  'app/main.py': '"""Entry point: the FastAPI application."""\nfrom fastapi import FastAPI\nfrom app.api import parcels\napp = FastAPI()\nif __name__ == "__main__":\n    pass\n',
  'app/api/__init__.py': '',
  'app/api/parcels.py': '"""HTTP routes for parcels."""\nfrom fastapi import APIRouter\nfrom app.services.tracking import track\nrouter = APIRouter(prefix="/parcels")\n@router.get("/{pid}")\ndef get_parcel(pid: int):\n    return track(pid)\n',
  'app/services/__init__.py': '',
  'app/services/tracking.py': '"""Business rules for tracking a parcel."""\ndef track(pid):\n    return pid\n',
}

let folder = ''
test.beforeAll(() => {
  folder = mkdtempSync(join(tmpdir(), 'aether-e2e-snapshot-'))
  for (const [name, text] of Object.entries(FILES)) {
    const target = join(folder, ...name.split('/'))
    mkdirSync(dirname(target), { recursive: true })
    writeFileSync(target, text)
  }
})
test.afterAll(() => { if (folder) rmSync(folder, { recursive: true, force: true }) })

test('add a folder, ask about it, and get an answer from its snapshot even after the folder is gone', async ({ page }) => {
  const problems = watch(page)
  await page.goto('/projects')
  await page.getByLabel('Full path of the project folder').fill(folder)
  await page.getByRole('button', { name: /Preview/ }).click()
  await expect(page.getByLabel('What the code shows')).toBeVisible()
  await page.getByRole('button', { name: /Accept this snapshot/ }).click()
  await expect(page.getByText(/integrity verified/)).toBeVisible({ timeout: 30_000 })
  await expect(page.getByLabel('What the code shows').getByText('observed').first()).toBeVisible()

  rmSync(folder, { recursive: true, force: true })   // the original is gone: nothing may depend on it

  await page.getByRole('button', { name: 'Explain this project' }).click()
  await page.getByRole('button', { name: 'Ask', exact: true }).click()
  await expect(page).toHaveURL(/\/planning\/[0-9a-f]+/)
  const answer = page.getByLabel('Answer from the project snapshot')
  await expect(answer).toBeVisible({ timeout: 30_000 })
  await expect(answer.getByText(/integrity verified/)).toBeVisible()
  await expect(answer.getByText('GET /parcels/{pid} → get_parcel (FastAPI)')).toBeVisible()
  await expect(answer.getByText(/the original folder was not read/)).toBeVisible()
  await expect(page.getByText("AETHER answers this from the project's snapshot.")).toBeVisible()
  await expect(page.getByRole('button', { name: /Approve/ })).toHaveCount(0)   // nothing to approve: nothing is built
  expect(problems).toEqual([])
})

test('a review is answered read-only with potential issues, never confirmed bugs', async ({ page }) => {
  const problems = watch(page)
  await page.goto('/projects')
  await page.getByRole('link', { name: /aether e2e snapshot/i }).first().click()
  await page.getByLabel('What would you like to know?').fill('Identify potential issues in this codebase')
  await page.getByRole('button', { name: 'Ask', exact: true }).click()
  await expect(page).toHaveURL(/\/planning\/[0-9a-f]+/)
  const answer = page.getByLabel('Answer from the project snapshot')
  await expect(answer).toBeVisible({ timeout: 30_000 })
  await expect(answer.getByText('Review of the project')).toBeVisible()
  await expect(answer.getByText(/No bug is confirmed/)).toBeVisible()
  await expect(answer.getByText('confirmed observation').first()).toBeVisible()
  await expect(page.getByText("AETHER answers this from the project's snapshot.")).toBeVisible()
  await expect(page.getByRole('button', { name: /Approve/ })).toHaveCount(0)
  expect(problems).toEqual([])
})

test('an extension request is recognised, tied to the snapshot, and refused for the missing capability', async ({ page }) => {
  const problems = watch(page)
  await page.goto('/projects')
  await page.getByRole('link', { name: /aether e2e snapshot/i }).first().click()
  await page.getByLabel('What would you like to know?').fill('Add a weight field to the parcel model')
  await page.getByRole('button', { name: 'Ask', exact: true }).click()
  await expect(page).toHaveURL(/\/planning\/[0-9a-f]+/)
  await expect(page.getByText('AETHER cannot do this yet.')).toBeVisible({ timeout: 30_000 })
  await expect(page.getByText(/edit a copy of the code/).first()).toBeVisible()
  await expect(page.getByText(/Mission 2\.7/).first()).toBeVisible()
  await expect(page.getByText(/Tied to project/)).toBeVisible()
  await expect(page.getByRole('button', { name: /Approve/ })).toHaveCount(0)
  expect(problems).toEqual([])
})
