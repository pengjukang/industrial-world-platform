import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import type { CameraBookmark, WorldDocument } from '@forgeworld/schema'
import { looksStraightDown, planView } from './planView.ts'

const FOV = 42
const INSETS = { left: 312, right: 0, top: 112, bottom: 156 }

for (const id of ['es_hsm_v31', 'hsm_hot_strip_mill', 'tcm5_plant', 'ai_datacenter']) {
  const world: WorldDocument = JSON.parse(
    readFileSync(new URL(`../../../../worlds/${id}.world.json`, import.meta.url), 'utf8')
  )

  test(`the plan view of ${id} shows every bay beside the panels`, () => {
    const straightDown = world.cameras.filter((c: CameraBookmark) => looksStraightDown(c)).map((c) => c.id)
    assert.deepEqual(straightDown, ['plan'])

    for (const view of [{ width: 1500, height: 900 }, { width: 1100, height: 900 }, { width: 2400, height: 1000 }]) {
      const cam = planView(world, view, INSETS, FOV)!
      for (const bay of world.buildings) {
        for (const [sx, sz, y] of [[-1, -1, 0], [1, 1, 0], [-1, 1, 1], [1, -1, 1]]) {
          // Project the corner by hand: straight down, screen right is +x and screen down is +z.
          const depth = cam.position[1] - (bay.position[1] + y * bay.dimensions[1])
          const pixels = view.height / 2 / Math.tan((FOV * Math.PI) / 360) / depth
          const px = view.width / 2 + (bay.position[0] + (sx * bay.dimensions[0]) / 2 - cam.target[0]) * pixels
          const py = view.height / 2 + (bay.position[2] + (sz * bay.dimensions[2]) / 2 - cam.target[2]) * pixels
          assert.ok(px > INSETS.left && px < view.width, `${bay.id} x ${px} at ${view.width}`)
          assert.ok(py > INSETS.top && py < view.height - INSETS.bottom, `${bay.id} y ${py}`)
        }
      }
    }
  })
}
