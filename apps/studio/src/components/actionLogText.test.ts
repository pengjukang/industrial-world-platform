import assert from 'node:assert/strict'
import { test } from 'node:test'
import { askedLine } from './actionLogText.ts'

test('says in one line what was asked for', () => {
  const line = askedLine({ reserve_pct: 60, grid_limit_mw: null, breakers: { hv_sst_1: false, dc_feeder_2: true } })
  assert.equal(line, 'reserve_pct 60, breakers hv_sst_1 off, dc_feeder_2 on')
  assert.equal(askedLine('{"cut": "long…'), '{"cut": "long…')
})
