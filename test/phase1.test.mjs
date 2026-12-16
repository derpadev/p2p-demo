import assert from 'node:assert/strict'
import test from 'node:test'

import { timestampMs, validateTelemetryRecords } from '../scripts/check-telemetry-continuity.mjs'

test('timestampMs prefers relay receive time', () => {
  assert.ok(Math.abs(timestampMs({ received_at: 1795766458.0945394, ts: 1795766457996 }) - 1795766458094.539) < 1)
})

test('validates runId, increasing timestamps, and gap', () => {
  const records = [
    { runId: 'r1', received_at: 100 },
    { runId: 'other', received_at: 101 },
    { runId: 'r1', received_at: 101 },
  ]
  assert.deepEqual(validateTelemetryRecords(records, 'r1', 2, 45000), { records: 2, largestGapMs: 1000 })
})

test('rejects duplicate timestamps', () => {
  const records = [
    { runId: 'r1', received_at: 100 },
    { runId: 'r1', received_at: 100 },
  ]
  assert.throws(() => validateTelemetryRecords(records, 'r1', 2, 45000), /strictly increasing/)
})

test('rejects excessive gaps', () => {
  const records = [
    { runId: 'r1', received_at: 100 },
    { runId: 'r1', received_at: 200 },
  ]
  assert.throws(() => validateTelemetryRecords(records, 'r1', 2, 100), /gap/)
})
