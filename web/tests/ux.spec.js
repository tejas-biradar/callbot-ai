import { test, expect } from '@playwright/test'

const SHOTS = 'screenshots'

// A barrier-rich account so GraphRAG surfacing + ACK_CONCERN actually demonstrate.
const REP = 'is_001'
const LINES = [
  'Hi, just wrapped up my visit with Dr. Chen.',
  'We focused on Tremfya for her plaque psoriasis patients.',
  "She's frustrated the dermatology pathway favors a competitor IL-23 inhibitor.",
  'I left 5 samples of Tremfya for her to try.',
  'One of her patients reported a bad rash after starting.',
]

async function sendTurn(page, text) {
  const ta = page.locator('.composer-bar textarea')
  await expect(ta).toBeEnabled()
  await ta.fill(text)
  await ta.press('Enter')
  // a streaming bot bubble appears, then settles (cursor gone) and the composer re-enables
  await page.waitForTimeout(400)
  await expect(ta).toBeEnabled({ timeout: 45000 })
  await expect(page.locator('.cursor')).toHaveCount(0, { timeout: 45000 })
}

test('callbot mission-control cockpit — live UX', async ({ page }) => {
  // 1) setup
  await page.goto('/')
  await expect(page.locator('.setup-card')).toBeVisible()
  await page.screenshot({ path: `${SHOTS}/01-setup.png` })

  // 2) start a call on the barrier-rich rep
  await page.fill('.setup input', REP)
  await page.click('button:has-text("Load HCPs")')
  await expect(page.locator('.field select')).toBeVisible({ timeout: 20000 })
  await page.click('button:has-text("Start call")')
  await expect(page.locator('.conv-tab')).toBeVisible({ timeout: 90000 })

  // 3) run the conversation
  for (const line of LINES) await sendTurn(page, line)
  await expect(page.locator('.bubble-row.bot').first()).toBeVisible()
  await page.waitForTimeout(1500) // let the ~600ms trace poller catch up
  await page.screenshot({ path: `${SHOTS}/02-conversation.png` })

  // 4) GraphRAG — let the force layout settle
  await page.click('.tb-tab:has-text("GraphRAG")')
  await expect(page.locator('.graph-canvas canvas')).toBeVisible()
  await page.waitForTimeout(3000)
  await page.screenshot({ path: `${SHOTS}/03-graphrag.png` })

  // 5) Engine Room — two-speed timeline (trace-driven; allow the poller to deliver)
  await page.click('.tb-tab:has-text("Engine Room")')
  await expect(page.locator('.metrics')).toBeVisible()
  await expect(page.locator('.timeline')).toBeVisible({ timeout: 30000 })
  await page.waitForTimeout(600)
  await page.screenshot({ path: `${SHOTS}/04-engine-room.png` })

  // 6) Wire — live transaction feed (poller brings events in)
  await page.click('.tb-tab:has-text("Wire")')
  await page.waitForTimeout(1500)
  await expect(page.locator('.wire-row').first()).toBeVisible({ timeout: 10000 })
  await page.screenshot({ path: `${SHOTS}/05-wire.png` })

  // 7) End call → writeback modal
  await page.click('button:has-text("End call")')
  await expect(page.locator('.modal')).toBeVisible({ timeout: 150000 })
  await page.screenshot({ path: `${SHOTS}/06-writeback.png` })

  // a few sanity assertions for the report
  const wireCount = await page.locator('.wire-row').count().catch(() => 0)
  console.log('wire rows captured:', wireCount)
})
