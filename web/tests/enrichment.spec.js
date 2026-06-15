import { test, expect } from '@playwright/test'

// Proves the §E1 "graph gets enriched by a successful call" claim end-to-end, and that the
// enrichment is VISIBLE in the GraphRAG tab. The scenario is grounded for is_001's
// richest HCP (Dr. Aisha Chen, hcp_0034 — Tremfya / dermatology):
//   • a SPECIFIC access issue (prior-auth denial) -> a new in-call `barrier` node
//   • a forward COMMITMENT ("I'll send ...")      -> a new `commitment` node (NOT a barrier)
// Both enrichments are regex-gated and synchronous in the backend, so they are deterministic
// (no dependence on model output). We assert three ways: the rendered node counts grow, and
// the backend's own /graph export contains the prior-auth barrier + the commitment.
const SHOTS = 'screenshots'
const REP = 'is_001'

const LINES = [
  'Hi — yes, just wrapped up my visit with Dr. Chen on Tremfya for her plaque psoriasis patients.',
  'The pharmacy flagged a prior-authorization denial on Tremfya for two of her patients this week.',
  'I left 5 samples of Tremfya so she can get those patients started.',
  "I'll send over the formulary dossier and the prior-auth appeal template next week.",
]

async function sendTurn(page, text) {
  const ta = page.locator('.composer-bar textarea')
  await expect(ta).toBeEnabled({ timeout: 45000 })
  await ta.fill(text)
  await ta.press('Enter')
  await page.waitForTimeout(400) // streaming bubble appears
  await expect(ta).toBeEnabled({ timeout: 45000 }) // ...then settles + composer re-enables
  await expect(page.locator('.cursor')).toHaveCount(0, { timeout: 45000 })
}

// Read a node-kind count from the GraphRAG side panel (.graph-counts). 0 when the kind
// has no nodes (the row isn't rendered).
async function graphCount(page, kind) {
  const row = page.locator('.gc-row').filter({
    has: page.locator('.gc-kind', { hasText: new RegExp(`^${kind}$`) }),
  })
  if ((await row.count()) === 0) return 0
  const txt = (await row.locator('.gc-num').first().innerText()).trim()
  return parseInt(txt, 10) || 0
}

test('a successful call enriches the hot graph — visible in GraphRAG', async ({ page }) => {
  // Capture the real (full) session id from POST /calls so we can cross-check the backend
  // graph directly — the TopBar only shows a truncated id.
  let sid = null
  page.on('response', async (res) => {
    if (res.request().method() === 'POST' && res.url().endsWith('/calls')) {
      try { sid = (await res.json()).session_id } catch { /* not this one */ }
    }
  })

  // 1) start a live call as the barrier-rich rep (auto-picks the richest HCP = Dr. Chen)
  await page.goto('/')
  await expect(page.locator('.setup-card')).toBeVisible()
  await page.fill('.setup input', REP)
  await page.click('button:has-text("Load HCPs")')
  await expect(page.locator('.field select')).toBeVisible({ timeout: 20000 })
  await page.click('button:has-text("Start call")')
  await expect(page.locator('.conv-tab')).toBeVisible({ timeout: 200000 })
  expect(sid, 'captured full session id from POST /calls').toBeTruthy()

  // 2) BASELINE — read the hot graph BEFORE the debrief adds anything
  await page.click('.tb-tab:has-text("GraphRAG")')
  await expect(page.locator('.graph-canvas canvas')).toBeVisible()
  await page.waitForTimeout(2000) // let the layout settle for a clean baseline shot
  const barriersBefore = await graphCount(page, 'barrier')
  const commitsBefore = await graphCount(page, 'commitment')
  await page.screenshot({ path: `${SHOTS}/enrich-01-baseline.png` })

  // 3) DEBRIEF — run the grounded scenario
  await page.click('.tb-tab:has-text("Conversation")')
  await expect(page.locator('.conv-tab')).toBeVisible()
  for (const line of LINES) await sendTurn(page, line)
  await page.waitForTimeout(1200) // let the ~600ms graph refresh land

  // 4) AFTER — the graph must have GROWN: the prior-auth barrier + the commitment node
  await page.click('.tb-tab:has-text("GraphRAG")')
  await expect(page.locator('.graph-canvas canvas')).toBeVisible()
  await expect
    .poll(() => graphCount(page, 'barrier'), { timeout: 20000 })
    .toBeGreaterThan(barriersBefore)
  const barriersAfter = await graphCount(page, 'barrier')
  const commitsAfter = await graphCount(page, 'commitment')
  await page.waitForTimeout(2500) // settle the force layout for the after shot
  await page.screenshot({ path: `${SHOTS}/enrich-02-after.png` })

  // 5) GROUND TRUTH — assert the backend graph itself, not just the rendered counts
  const g = await page.request.get(`/calls/${sid}/graph`).then((r) => r.json())
  const inCall = (g.account_barriers || []).filter((b) => b.source === 'in_call')
  const priorAuthNode = (g.account_barriers || []).some((b) =>
    /prior[\s-]?auth|denial/i.test(b.text || b.label || ''),
  )
  const commitNode = (g.open_commitments || []).some((c) =>
    /send|dossier|template/i.test(c.text || ''),
  )

  console.log(
    `barriers: ${barriersBefore} -> ${barriersAfter} | ` +
      `commitments: ${commitsBefore} -> ${commitsAfter} | ` +
      `in_call barriers: ${inCall.length} | ` +
      `prior-auth node: ${priorAuthNode} | commitment node: ${commitNode}`,
  )

  expect(barriersAfter, 'barrier count grew in the rendered graph').toBeGreaterThan(barriersBefore)
  expect(commitsAfter, 'commitment count grew in the rendered graph').toBeGreaterThan(commitsBefore)
  expect(inCall.length, 'at least one in-call barrier written to the graph').toBeGreaterThan(0)
  expect(priorAuthNode, 'prior-auth barrier present in the backend graph').toBeTruthy()
  expect(commitNode, 'commitment present in the backend graph').toBeTruthy()
})
