import fs from 'node:fs'
import path from 'node:path'

export function timestampMs(record) {
  if (Number.isFinite(record.received_at)) return record.received_at * 1000
  if (Number.isFinite(record.receivedAt)) return record.receivedAt
  if (Number.isFinite(record.ts)) return record.ts
  return NaN
}

export function validateTelemetryRecords(records, runId, minimumRecords = 1, maxGapMs = 45000) {
  const telemetry = records.filter((record) => record.runId === runId)
  if (telemetry.length < minimumRecords) {
    throw new Error(`Expected at least ${minimumRecords} telemetry record(s) for runId ${runId}; found ${telemetry.length}`)
  }

  let previous = NaN
  let largestGap = 0
  for (const record of telemetry) {
    const timestamp = timestampMs(record)
    if (!Number.isFinite(timestamp)) throw new Error(`Record has no valid timestamp: ${JSON.stringify(record)}`)
    if (Number.isFinite(previous) && timestamp <= previous) {
      throw new Error(`Telemetry timestamps are not strictly increasing at ${timestamp}`)
    }
    if (Number.isFinite(previous)) largestGap = Math.max(largestGap, timestamp - previous)
    previous = timestamp
  }
  if (largestGap > maxGapMs) {
    throw new Error(`Telemetry gap ${largestGap} ms exceeds allowed ${maxGapMs} ms`)
  }
  return { records: telemetry.length, largestGapMs: largestGap }
}

function main() {
  const args = process.argv.slice(2)
  const runId = args.find((arg) => !arg.startsWith('--'))
  if (!runId) {
    console.error('Usage: node scripts\\check-telemetry-continuity.mjs <runId> [--min N] [--max-gap-ms N]')
    process.exit(1)
  }
  const value = (name, def) => {
    const i = args.indexOf(name)
    return i >= 0 && Number.isFinite(Number(args[i + 1])) ? Number(args[i + 1]) : def
  }
  const file = path.join('results', `${runId}.telemetry.jsonl`)
  if (!fs.existsSync(file)) throw new Error(`Telemetry file not found: ${file}`)
  const records = fs.readFileSync(file, 'utf8').split(/\r?\n/).filter(Boolean).map((line) => JSON.parse(line))
  const result = validateTelemetryRecords(records, runId, value('--min', 1), value('--max-gap-ms', 45000))
  console.log(`telemetry continuity ok: ${result.records} records, largest gap ${result.largestGapMs} ms`)
}

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(process.cwd(), 'scripts', 'check-telemetry-continuity.mjs')) {
  try { main() } catch (error) { console.error(error.message); process.exit(1) }
}
