# Task: Device-capability side channel for p2p-media-loader

You are working in a fork of `Novage/p2p-media-loader` (pnpm monorepo, TypeScript, vitest). Build a **side channel** that shares each device's hardware/load stats with every other peer in a test session, keyed by the library's P2P peer ID. A later task will use this data in peer selection; **this task only builds the plumbing**.

Three parts:

1. **Device agent** (Python): runs on each test device and serves its own stats on `ws://127.0.0.1:8765`.
2. **Capability relay** (Python): one central WebSocket server that every browser connects to.
3. **Library integration** (TypeScript, `packages/p2p-media-loader-core`): the browser reads stats from its local agent, attaches its own `peerId`, publishes to the relay, and keeps a store of every other peer's stats.

The **browser does the joining**. The Python agent never knows the peer ID. Only the browser knows both its peer ID and its local stats.

```
[device-agent.py on device X] --ws://127.0.0.1:8765--> [browser tab on device X]
                                                          | adds its own peerId
                                                          v
                                             [relay.py, central WebSocket]
                                                          |
                                              broadcast to every tab
                                                          v
                                    CapabilityStore: Map<peerId, entry> in each tab
```

---

## 0. Ground rules

- Do **not** change peer-selection behavior. Leave `selectPeerForDownload` in `src/p2p/loader.ts` and the peer protocol (`src/p2p/peer-protocol.ts`, `src/p2p/commands/`) alone.
- The feature is **off by default**. If neither config URL is set, nothing connects and nothing changes.
- The side channel must **never break playback**: no thrown errors, no awaiting it on the load path, reconnect quietly, and treat missing data as "unknown".
- Add **no new runtime dependencies** to `p2p-media-loader-core`. Use the browser's built-in `WebSocket`.
- Match the repo style: TypeScript strict, `#private` fields like the existing classes, `debug` loggers named `p2pml-core:capabilities:*`, `.js` import suffixes. `pnpm lint`, `pnpm type-check` and `pnpm test` must pass.
- Python: 3.10+, dependencies are `psutil` and `websockets>=13`, using the `websockets.asyncio.server` / `websockets.asyncio.client` APIs (not the legacy ones). Put dependencies in a `requirements.txt` next to each script.

---

## 1. Message contract (implement exactly this)

Every message is a JSON text frame containing `"type"` and `"v": 1`. Receivers drop messages that don't parse, have an unknown `type`, or have `v !== 1`. Log them at debug level and never throw. Timestamps are Unix epoch milliseconds.

### 1a. Device agent → browser (local)

```json
{
  "type": "device_specs",
  "v": 1,
  "ts": 1793146000000,
  "static": {
    "deviceLabel": "lab-laptop-2",
    "platform": "Linux-6.8-x86_64",
    "cpuCountLogical": 8,
    "cpuCountPhysical": 4,
    "memTotalBytes": 17179869184
  },
  "dynamic": {
    "cpuPercent": 23.5,
    "memAvailableBytes": 8589934592,
    "netUpBps": 125000,
    "netDownBps": 2400000,
    "batteryPercent": 81,
    "powerPlugged": true
  }
}
```

`batteryPercent` and `powerPlugged` are `null` when there's no battery. `netUpBps` / `netDownBps` are **bytes per second**, computed as the difference between successive `psutil.net_io_counters()` readings divided by the elapsed time. They are device-wide, not just the browser.

### 1b. Browser → relay

Sent once after each successful connect or reconnect:

```json
{ "type": "hello", "v": 1, "peerId": "-PM0400-AbC123xyz789" }
```

Sent whenever new local specs arrive, throttled to at most 1 per second:

```json
{ "type": "capabilities", "v": 1, "peerId": "-PM0400-AbC123xyz789", "ts": 1793146000000,
  "specs": { "static": { }, "dynamic": { } } }
```

Optional message, reserved for the future scheduler task. The relay must accept it now:

```json
{ "type": "decision_log", "v": 1, "peerId": "...", "ts": 1793146000000, "data": { } }
```

### 1c. Relay → browser

Sent immediately after it receives `hello`:

```json
{ "type": "snapshot", "v": 1, "entries": [ { "peerId": "...", "ts": 0, "specs": { } } ] }
```

Broadcast to every **other** connected client when a `capabilities` message arrives: the same `capabilities` message shape as in 1b.

Broadcast when a client's socket closes:

```json
{ "type": "peer_left", "v": 1, "peerId": "..." }
```

---

## 2. Device agent: `tools/device-agent/device_agent.py`

- CLI (argparse): `--host 127.0.0.1`, `--port 8765`, `--interval 1.0` (seconds), `--label` (default: `socket.gethostname()`), `--allowed-origin` (repeatable; default `http://localhost:5173`, `https://localhost:5173`, the demo's Vite dev server).
- Bind to **127.0.0.1 only**, never `0.0.0.0`.
- Check the `Origin` header during the handshake and reject origins that aren't allowed. Any website the user visits could otherwise read these stats from `ws://localhost`.
- Use one sampling loop shared by all connected clients. Every `--interval`, build a `device_specs` message and send it to every connected client. Also send the latest message right away when a client connects.
- `static` is computed once at startup. Prime `psutil.cpu_percent(interval=None)` once at startup so the first reading isn't 0.0.
- `psutil.sensors_battery()` can return `None` or raise on some platforms. Wrap it and emit `null`s.
- Exit cleanly on Ctrl+C. Log connect/disconnect and the origin to stdout.
- Write `tools/device-agent/README.md` covering install (`pip install -r requirements.txt`), how to run it, and the Safari caveat: some browsers may block an HTTPS page from opening `ws://localhost`. Chrome and Firefox treat localhost as a secure origin.

## 3. Capability relay: `tools/capability-relay/relay.py`

- CLI: `--host 0.0.0.0`, `--port 8787`, `--log-file runs/<timestamp>.jsonl`, `--ttl 15` (seconds).
- State: `peerId → {ts, specs, received_at}` plus `websocket → peerId`.
- On `hello`: register the socket and reply with `snapshot` (entries that aren't stale). A second `hello` on the same socket replaces the peerId.
- On `capabilities`: reject it if `peerId` doesn't match the socket's `hello` peerId. Otherwise store it and broadcast to all other sockets.
- On `decision_log`: don't broadcast; just log it.
- On close: remove the socket's entry and broadcast `peer_left`.
- Every 5 s, delete entries older than `--ttl` by `received_at` and broadcast `peer_left` for each.
- Append **every** valid inbound message to the JSONL log with fields `received_at` and `from_peer_id`. This log is the raw data for later baseline-vs-new-scheduler comparisons.
- If one client's send fails, the broadcast to everyone else must still go through (use `websockets.broadcast` or gather with exception handling).
- Write a short `README.md`.

## 4. Library integration: `packages/p2p-media-loader-core`

### 4a. New folder `src/capabilities/`

- `types.ts`: TS types mirroring section 1 (`DeviceSpecs`, `DeviceSpecsStatic`, `DeviceSpecsDynamic`, the message unions) plus:
  ```ts
  export type CapabilityEntry = {
    peerId: string;
    specs: DeviceSpecs;
    remoteTs: number;     // sender's timestamp, for logging only
    receivedAt: number;   // performance.now() on THIS device, use this for staleness
  };
  ```
  Device clocks are not synced, so staleness must be based on `receivedAt`, never `remoteTs`.
- `validate.ts`: hand-written type guards (no zod). Check that numeric fields are finite numbers ≥ 0 (or `null` where allowed) and strings are strings, and drop unknown extra fields. Treat everything from the network as untrusted.
- `reconnecting-socket.ts`: a small wrapper around `WebSocket` with exponential backoff (500 ms up to 30 s, with jitter), `onOpen` / `onMessage(parsedJson)` / `send(obj)` / `destroy()`. Sending while disconnected silently drops the message. If `typeof WebSocket === "undefined"` (Node / SSR / tests without a mock), it becomes a no-op.
- `capability-store.ts`:
  ```ts
  export class CapabilityStore {
    get(peerId: string, maxAgeMs?: number): CapabilityEntry | undefined; // undefined if stale
    getAll(): ReadonlyMap<string, CapabilityEntry>;
    getLocal(): DeviceSpecs | undefined;  // this device's latest specs
    // internal: upsert, remove, clear, setLocal
  }
  ```
  `maxAgeMs` defaults to 10 000.
- `capability-reporter.ts`: owns the two sockets and does the joining.
  - Connects to `localDeviceAgentUrl`. On each valid `device_specs`, it calls `store.setLocal(...)` and (throttled to 1/s) sends a `capabilities` message with **this Core's `peerId`** to the relay.
  - Connects to `capabilityRelayUrl`. On open, it sends `hello`, then re-sends the latest local specs if it has any. On `snapshot`, it replaces all remote entries. On `capabilities`, it upserts (ignoring its own peerId). On `peer_left`, it removes.
  - Has `sendDecisionLog(data: unknown)` for the future scheduler. It's a no-op when the relay isn't connected.
  - Has `destroy()`, which closes both sockets and clears timers.
  - If only the relay URL is set, it still receives other peers' data. If only the agent URL is set, it only fills `getLocal()`.

### 4b. Config

Add to `CommonCoreConfig` in `src/types.ts` (with TSDoc like the neighboring fields) and to `Core.DEFAULT_COMMON_CORE_CONFIG` in `src/core.ts`:

```ts
/** ws(s) URL of the central capability relay. Undefined disables publishing/receiving. */
capabilityRelayUrl: string | undefined;
/** URL of the local device agent, e.g. "ws://127.0.0.1:8765". Undefined disables local specs. */
localDeviceAgentUrl: string | undefined;
```

Both default to `undefined`. These are constructor-only settings: make sure `applyDynamicConfig` ignores them, the same way the existing tests in `test/config-guard.test.ts` check that `swarmId` and `streamSwarmIdBuilder` are ignored.

### 4c. Wiring in `src/core.ts`

- In the constructor, after `this.peerId` is generated: if either URL is set, create a `CapabilityStore` and a `CapabilityReporter(peerId, store, urls)`.
- Add public `getPeerId(): string` and `getCapabilityStore(): CapabilityStore | undefined` (with TSDoc). Export the capability types from `src/index.ts`.
- Call `reporter.destroy()` from Core's existing destroy/cleanup path. Find it and hook it in. Don't create a new lifecycle.
- Pass the store down **as an optional trailing constructor parameter** through `HybridLoader` (`src/hybrid-loader.ts`) → `P2PLoadersContainer` (`src/p2p/loaders-container.ts`) → `P2PLoader` (`src/p2p/loader.ts`), and keep it in a `#capabilityStore` field on `P2PLoader`. Don't use it yet. Add a `// TODO(scheduler): use #capabilityStore in peer selection` comment next to the `selectPeerForDownload(...)` call in `downloadSegment`.

### 4d. Peer-ID check

The plan assumes the `peerId` a remote browser sends in `hello` (its own `Core.peerId`) is the **same string** this browser sees as `event.peerId` in `P2PLoader`'s peer-connected handler (which becomes `Peer.id`). Verify this by reading the `src/webtorrent/` code path, and add a debug log in the peer-connected handler:

```ts
this.#capabilitiesLogger(
  `peer ${event.peerId} connected; capabilities ${this.#capabilityStore?.get(event.peerId) ? "known" : "unknown"}`,
);
```

If the IDs are encoded differently (for example hex vs raw), write a normalization helper in `src/capabilities/` and use it in both places. Don't silently paper over it.

### 4e. Demo hook-up (`packages/p2p-media-loader-demo`)

Find where the demo constructs its loader/Core config. Read `?relay=` and `?agent=` from the page URL and pass them as `capabilityRelayUrl` / `localDeviceAgentUrl`. Then two tabs or devices can run a test like this: `http://localhost:5173/?relay=ws://<laptop-ip>:8787&agent=ws://127.0.0.1:8765`.

---

## 5. Tests (`packages/p2p-media-loader-core/test/capabilities.test.ts`, vitest)

Use a fake `WebSocket` class installed with `vi.stubGlobal`, and fake timers.

- The validator accepts the sample messages from section 1 and rejects negative, `NaN`, wrong-type, missing-field and `v: 2` variants.
- The reporter sends `hello` on relay open, then a `capabilities` message with the Core's peerId after a local `device_specs` arrives.
- Throttling: 5 `device_specs` within 1 s produce at most 2 `capabilities` sends.
- `snapshot` replaces the store, `capabilities` upserts, `peer_left` removes, and the reporter's own peerId is never stored as a remote.
- Staleness: `get(id, 10_000)` returns `undefined` once 10 s of fake time has passed since `receivedAt`.
- Reconnect: after the relay socket closes, it reconnects with backoff and re-sends `hello` plus the latest specs.
- With no URLs set, `new Core()` creates no `WebSocket`, and `getCapabilityStore()` is `undefined`.
- `applyDynamicConfig` ignores both new keys.

---

## 6. Done when

- [ ] `python tools/device-agent/device_agent.py` streams `device_specs` to a client once per second, and rejects a disallowed Origin.
- [ ] `python tools/capability-relay/relay.py` relays between two clients, sends `snapshot` and `peer_left`, and writes JSONL.
- [ ] Two demo tabs (or two devices) using `?relay=…&agent=…` each have the other's entry in `core.getCapabilityStore().getAll()`, keyed by an ID that matches the `Peer.id` in the other tab (confirmed with the 4d debug log; turn it on with `localStorage.debug = "p2pml-core:*"`).
- [ ] Killing the relay or agent mid-playback doesn't interrupt video, and restarting it reconnects automatically.
- [ ] `pnpm lint && pnpm type-check && pnpm test` pass from the repo root.
- [ ] No changes to `selectPeerForDownload` behavior or the peer protocol.