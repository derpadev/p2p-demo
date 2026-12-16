# P2P video streaming demo

Local lab that compares P2P video streaming against CDN-only streaming using headless Chrome peers with throttled CPUs.

P2P peers use the locally built `p2p-media-loader` Core and HLS adapter bundles in `site\vendor\`. Both are built from the same 4.0.0 fork. Without a configured peer-selection scorer, segment selection remains weighted by each peer's recent download bandwidth.

Run commands from this folder (the one containing `package.json`). Commands
are written for Windows PowerShell or CMD.

## 1. One-time setup

```powershell
npm install
python -m pip install -r tools\device-agent\requirements.txt
python -m pip install -r tools\capability-relay\requirements.txt
```

Google Chrome must be installed; Playwright launches it using
`channel: 'chrome'`. Python 3.10 or later is required for the device agent and
relay.

## 2. Start everything with one command

Start the services and open the dashboard, where you can choose the demo mode
and start or stop runs:

```powershell
npm run start:demo
```

This opens four separate Command Prompt windows for the tracker, demo/CDN
server, device agent, and capability relay. After their health checks pass, it
opens `http://localhost:8080/dashboard`. Start the demo from the dashboard;
the dashboard's default configuration uses 10 peers. The service windows stay
open after a run; press `Ctrl+C` in each one when finished.

The script requires ports `8000`, `8080`, `8765`, and `8787` to be free. It
stops with a clear error if one is already in use, rather than starting a
duplicate service.

For an optional terminal-launched smoke test instead of the dashboard, pass
`-SmokeRun`. That mode launches four peers by default, runs headless, and
takes about 3 minutes 15 seconds. Use `-Headed` to show the browser windows:

```powershell
npm run start:demo -- -SmokeRun -RunName smoke-check -Peers 4 -Interval 5 -CapMbps 4 -Headed
```

Useful options:

| Option | Default | Description |
|---|---:|---|
| `-SmokeRun` | off | Run the terminal-launched smoke test instead of opening the dashboard |
| `-RunName` | timestamped | Name used for smoke-run result files |
| `-Peers` | `4` | Number of browser peers in a smoke run |
| `-Interval` | `5` | Seconds between peers joining in a smoke run |
| `-CapMbps` | `4` | Shared CDN bandwidth cap; `0` means unlimited |
| `-Headed` | off | Show browser windows in a smoke run |
| `-NoP2P` | off | Run a smoke test CDN-only; browser hardware telemetry is not collected in this mode |
| `-ServicesOnly` | off | Start services without automatically opening the dashboard |
| `-DryRun` | off | Print the planned commands without opening service windows |

The `-ServicesOnly` option is useful if you want to open the dashboard yourself
or already have it open:

```powershell
npm run start:demo -- -ServicesOnly
```

Otherwise the dashboard opens automatically when the services are healthy.

## 3. What gets recorded

- `results\<runName>.jsonl` and `results\<runName>.server.jsonl` contain the
  demo's playback and CDN-server measurements.
- `results\<runName>.telemetry.jsonl` contains the relay's run-associated
  telemetry, including the run ID and viewer label.
- `results\telemetry-history\<deviceLabel>.jsonl` contains periodic hardware
  history samples (one per device per configured history interval).
- `runs\capabilities.jsonl` is the relay's raw inbound JSONL log. It is
  append-only when you keep the same `--log-file`, so it can contain multiple
  runs.

Check relay status while it is running:

```powershell
curl http://127.0.0.1:8787/__telemetry
```

Check a completed run's telemetry continuity (replace the name with the
`-RunName` used above):

```powershell
node scripts\check-telemetry-continuity.mjs smoke-check --min 1 --max-gap-ms 45000
```

The relay status endpoint reports connected clients and counters; the
hardware samples themselves are in the JSONL files.

## 4. Start services manually

If you don't want the one-command launcher, open four terminals in the project
folder and start one service in each:

```powershell
node tracker.mjs
```

```powershell
node server.mjs 4
```

The number is the total CDN cap in Mbit/s shared by all segment downloads
(`0` = unlimited). You can change it without a restart:

```powershell
curl "http://localhost:8080/__cap?mbps=4"
curl "http://localhost:8080/__stats"
```

```powershell
python tools\device-agent\device_agent.py
```

```powershell
python tools\capability-relay\relay.py --host 127.0.0.1 --port 8787 --ttl 15 --log-file runs\capabilities.jsonl --results-dir results
```

After these services are ready, launch a run:

```powershell
node launcher\run.mjs smoke1 --peers 4 --interval 5 --relay ws://127.0.0.1:8787 --agent ws://127.0.0.1:8765
```

The device agent defaults to allowing the demo's `localhost:8080` origins. Add
each additional page origin with a repeatable `--allowed-origin` option.
The relay has no authentication; bind it to a trusted network only. The
one-command script binds it to loopback for local testing.

## Dashboard: P2P vs CDN only

Start the services using `npm run start:demo`; the dashboard opens automatically.
Pick a mode (CDN only, with P2P, or
both back to back), set the CDN cap, and press Start. Each run uses the same
launcher settings as the batches (10 peers, one every 5 s, same CPU profiles)
and takes about 4 minutes. The page shows the CDN sending rate, every peer's
quality, freezes and download split live, and compares the latest CDN-only
and P2P runs. Demo runs are saved in `results\` as
`demo-<time>-<mode>`.

For a proper CDN-only group to compare with `analyze.mjs`, add `--no-p2p` to a batch:

```
node launcher\batch.mjs cdnonly --runs 5 --peers 10 --interval 5 --cap 4 --no-p2p
node analysis\analyze.mjs cdnonly weighted
```

## 5. Smoke test and batch runs

```
node launcher\run.mjs smoke1 --peers 4 --interval 5
```

Add `--headed` to watch the browser windows. Start the services first with
`npm run start:demo` (then close or leave the dashboard open).

Run a batch:

```
node launcher\batch.mjs <group> [--runs 5] [--peers N] [--interval SEC] [--cap MBPS] [--gap SEC] [--overwrite]
```

- Runs the same scenario `--runs` times as `<group>-r1`, `<group>-r2`, ... (one call of `launcher\run.mjs` each).
- `--cap` sets the server cap through `/__cap` first; without it the server's current cap is used.
- `--gap` is the pause between runs (default 10 s).
- Refuses to start if results for `<group>` already exist; `--overwrite` deletes only that group's files first.
- Writes `results\<group>.config.json` (settings, peer mix, profiles, clip length, library versions, code hashes, and the status and problems of every run) and `results\<group>.batch.log` (full launcher output).
- Exits with code 1 if a run crashed. Runs with missing peers or peers that did not finish are kept and flagged.

Acceptance example:

```
node launcher\batch.mjs test --runs 2 --peers 4 --interval 5
```

Typical comparison workflow (pick peers and cap after calibration; keep them the same for both groups):

```
node launcher\batch.mjs cdnonly --runs 5 --peers 10 --interval 5 --cap 4 --no-p2p
node launcher\batch.mjs weighted --runs 5 --peers 10 --interval 5 --cap 4
```

## 6. Analysis and report

```
node analysis\analyze.mjs <groupA> [groupB]
```

Examples:

```
node analysis\analyze.mjs test
node analysis\analyze.mjs cdnonly weighted
```

Writes to `results\summary\`:

- `<group>_runs.csv`: per run status, CDN bytes, P2P down/up, stall seconds, problems
- `<group>_profiles.csv`: per run and profile, plus mean/min/max rows: stalls, stall seconds, share of peers that stalled, mean startup, upload bytes
- `<group>_quality_over_time.csv`: mean height per 5 s window, per run plus mean/min/max
- `<group>_quality_seconds.csv`: seconds per peer at each quality, per profile
- `<groupA>.html` or `<groupA>-vs-<groupB>.html`: report with four charts and the config tables. Open it in Chrome (charts need internet access to load Chart.js 4.4.1 from cdnjs).

```
start results\summary\test.html
```

## 7. Device capability plumbing (experimental)

The demo loads the locally built Core and HLS adapter bundles in
`site\vendor\`. They should be rebuilt from the same `p2p-media-loader` fork
and kept together. The adapter bundle expects the import-map name
`p2p-media-loader-core`; the current Hls.js script version matches the
adapter's build dependency.

The one-command setup is for local testing on one computer. For multiple
devices, each device needs its own agent; the relay and demo server must be
reachable over the network. The peer page currently advertises its tracker as
`ws://localhost:8000`, so remote devices won't join the same P2P swarm until
that tracker URL is changed to the tracker host's LAN address. The relay has
no authentication, and should only be exposed on a trusted test network.

For a manual browser test, use relay and local-agent URLs in the page URL:

```
http://localhost:8080/?relay=ws://192.168.1.20:8787&agent=ws://127.0.0.1:8765
```

Replace `192.168.1.20` with the relay host's LAN IP. On another device, use
the same relay URL and its own local agent URL. When opening the demo by a LAN
IP instead of `localhost`, add that page origin to the local agent's
`--allowed-origin` list.

To confirm Core peer IDs and capability status in the browser console, enable
the library debug logs and reload:

```js
localStorage.debug = "p2pml-core:*";
```

The Core logs each connected peer ID and whether its capability entry is
known. Capability sharing is plumbing only; peer selection does not use this
data yet.
