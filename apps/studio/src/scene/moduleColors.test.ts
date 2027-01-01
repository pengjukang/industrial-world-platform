import assert from 'node:assert/strict'
import { test } from 'node:test'
import { LINK_V, MODULE_COLORS, moduleColor } from './moduleColors.ts'

test('a module is coloured by its link voltage', () => {
  assert.equal(moduleColor(LINK_V, false), MODULE_COLORS.normal)
  assert.equal(moduleColor(LINK_V + 3, false), MODULE_COLORS.normal)
  assert.equal(moduleColor(1900, false), MODULE_COLORS.high)
  assert.equal(moduleColor(1200, false), MODULE_COLORS.low)
  assert.equal(moduleColor(0, false), MODULE_COLORS.empty)
  assert.equal(moduleColor(LINK_V, true), MODULE_COLORS.bypassed)
})
