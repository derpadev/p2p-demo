#!/usr/bin/env python3
import argparse
import asyncio
import json
import logging
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from websockets.asyncio.server import serve


LOG = logging.getLogger("capability-relay")


def valid_message(message):
    if not isinstance(message, dict) or message.get("v") != 1:
        return False
    kind = message.get("type")
    if kind == "hello":
        return isinstance(message.get("peerId"), str) and bool(message["peerId"])
    if kind == "capabilities":
        ts = message.get("ts")
        return (
            isinstance(message.get("peerId"), str)
            and bool(message["peerId"])
            and isinstance(ts, (int, float))
            and not isinstance(ts, bool)
            and math.isfinite(ts)
            and isinstance(message.get("specs"), dict)
        )
    if kind == "decision_log":
        ts = message.get("ts")
        return (
            isinstance(message.get("peerId"), str)
            and bool(message["peerId"])
            and isinstance(ts, (int, float))
            and not isinstance(ts, bool)
            and math.isfinite(ts)
            and "data" in message
        )
    if kind == "browser_identity":
        return (
            isinstance(message.get("peerId"), str)
            and bool(message["peerId"])
            and isinstance(message.get("runId"), str)
            and bool(message["runId"])
            and isinstance(message.get("viewerLabel"), str)
            and bool(message["viewerLabel"])
        )
    if kind in ("run_start", "run_end"):
        return isinstance(message.get("runId"), str) and bool(message["runId"])
    return False


async def run(args):
    log_path = Path(args.log_file)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    history_dir = Path(args.history_dir)
    history_dir.mkdir(parents=True, exist_ok=True)
    results_dir = Path(args.results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    entries = {}
    socket_peers = {}
    identities = {}  # peerId -> {runId, viewerLabel}
    active_run_id = None
    history_last_written = {}
    message_counts = {}
    log_lock = asyncio.Lock()

    def run_id_for(message, peer_id):
        if isinstance(message.get("runId"), str) and message["runId"]:
            return message["runId"]
        identity = identities.get(peer_id)
        if identity:
            return identity["runId"]
        return active_run_id

    def viewer_label_for(peer_id):
        identity = identities.get(peer_id)
        return identity["viewerLabel"] if identity else ""

    async def append_jsonl(path, record):
        path.parent.mkdir(parents=True, exist_ok=True)
        async with log_lock:
            with path.open("a", encoding="utf-8") as output:
                output.write(json.dumps(record, separators=(",", ":")) + "\n")
                output.flush()

    async def append_log(message, peer_id):
        nonlocal active_run_id
        kind = message["type"]
        message_counts[kind] = message_counts.get(kind, 0) + 1
        if message["type"] == "run_start":
            active_run_id = message["runId"]
        record = {
            **message,
            "received_at": time.time(),
            "from_peer_id": peer_id,
        }
        await append_jsonl(log_path, record)

        if message["type"] == "run_end":
            run_id = message["runId"]
            await append_jsonl(results_dir / f"{run_id}.telemetry.jsonl", {
                **record,
                "peerId": "",
                "viewerLabel": "",
            })
            active_run_id = None
            return

        peer_id_value = peer_id or message.get("peerId") or ""
        run_id = run_id_for(message, peer_id_value)
        if run_id:
            enriched = {
                **record,
                "runId": run_id,
                "peerId": peer_id_value,
                "viewerLabel": viewer_label_for(peer_id_value),
            }
            await append_jsonl(results_dir / f"{run_id}.telemetry.jsonl", enriched)

            if message["type"] == "browser_identity":
                identities[peer_id_value] = {
                    "runId": message["runId"],
                    "viewerLabel": message["viewerLabel"],
                }

            if message["type"] == "capabilities":
                static = message.get("specs", {}).get("static", {})
                device_label = static.get("deviceLabel")
                if isinstance(device_label, str) and device_label:
                    now = time.monotonic()
                    if now - history_last_written.get((run_id, peer_id_value), -999999) >= args.history_interval:
                        history_last_written[(run_id, peer_id_value)] = now
                        local_hour = datetime.now().hour
                        safe_label = "".join(
                            character if character.isalnum() or character in "-_" else "_"
                            for character in device_label
                        ) or "unknown"
                        await append_jsonl(history_dir / f"{safe_label}.jsonl", {
                            "type": "telemetry_history",
                            "v": 1,
                            "runId": run_id,
                            "peerId": peer_id_value,
                            "viewerLabel": viewer_label_for(peer_id_value),
                            "deviceLabel": device_label,
                            "ts": message.get("ts"),
                            "received_at": record["received_at"],
                            "localHour": local_hour,
                            "dayOfWeek": datetime.now().weekday(),
                            "specs": message.get("specs"),
                        })

    async def send(connection, message):
        try:
            await connection.send(json.dumps(message, separators=(",", ":")))
            return True
        except Exception:
            return False

    async def broadcast(message, exclude=None):
        recipients = [ws for ws in tuple(socket_peers) if ws is not exclude]
        if recipients:
            await asyncio.gather(*(send(ws, message) for ws in recipients))

    async def remove_peer(connection):
        peer_id = socket_peers.pop(connection, None)
        if peer_id is None:
            return
        if not any(other_id == peer_id for other_id in socket_peers.values()):
            entries.pop(peer_id, None)
            await broadcast({"type": "peer_left", "v": 1, "peerId": peer_id})

    async def handler(connection):
        try:
            async for raw in connection:
                try:
                    message = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    LOG.debug("dropping malformed JSON from %s", connection.remote_address)
                    continue
                if not valid_message(message):
                    LOG.debug("dropping invalid or unknown message from %s", connection.remote_address)
                    continue

                kind = message["type"]
                if kind in ("run_start", "run_end"):
                    await append_log(message, None)
                    continue
                if kind == "hello":
                    peer_id = message["peerId"]
                    previous_peer = socket_peers.get(connection)
                    if previous_peer is not None and previous_peer != peer_id:
                        await remove_peer(connection)
                    socket_peers[connection] = peer_id
                    await append_log(message, peer_id)
                    now = time.time()
                    snapshot = [
                        {"peerId": entry_peer, "ts": entry["ts"], "specs": entry["specs"]}
                        for entry_peer, entry in entries.items()
                        if now - entry["received_at"] <= args.ttl
                    ]
                    await send(connection, {"type": "snapshot", "v": 1, "entries": snapshot})
                else:
                    peer_id = socket_peers.get(connection)
                    if kind == "browser_identity":
                        identities[message["peerId"]] = {
                            "runId": message["runId"],
                            "viewerLabel": message["viewerLabel"],
                        }
                        await append_log(message, message["peerId"])
                        continue
                    await append_log(message, peer_id or message["peerId"])
                    if peer_id is None or message["peerId"] != peer_id:
                        LOG.debug("dropping %s without matching hello peerId", kind)
                        continue
                    if kind == "capabilities":
                        entries[peer_id] = {
                            "ts": message["ts"],
                            "specs": message["specs"],
                            "received_at": time.time(),
                        }
                        await broadcast(message, exclude=connection)
        finally:
            await remove_peer(connection)

    async def expire_entries():
        while True:
            await asyncio.sleep(5)
            now = time.time()
            expired = [
                peer_id for peer_id, entry in entries.items()
                if now - entry["received_at"] > args.ttl
            ]
            for peer_id in expired:
                entries.pop(peer_id, None)
                await broadcast({"type": "peer_left", "v": 1, "peerId": peer_id})

    async def process_request(connection, request):
        parsed = urlparse(request.path)
        if parsed.path != "/__telemetry":
            return None
        now = time.time()
        connected = [
            {
                "peerId": peer_id,
                "viewerLabel": viewer_label_for(peer_id),
                "runId": identities.get(peer_id, {}).get("runId") or active_run_id,
                "lastReportAgeMs": round(
                    max(0, now - entries[peer_id]["received_at"]) * 1000
                ) if peer_id in entries else None,
            }
            for peer_id in dict.fromkeys(socket_peers.values())
        ]
        body = json.dumps({
            "activeRunId": active_run_id,
            "connectedNodes": connected,
            "messageCounts": message_counts,
        }, separators=(",", ":"))
        response = connection.respond(200, body)
        response.headers["Content-Type"] = "application/json"
        response.headers["Cache-Control"] = "no-store"
        return response

    expiry_task = asyncio.create_task(expire_entries())
    try:
        async with serve(handler, args.host, args.port, process_request=process_request):
            LOG.info("capability relay listening on ws://%s:%s; log=%s", args.host, args.port, log_path)
            await asyncio.Future()
    finally:
        expiry_task.cancel()
        try:
            await expiry_task
        except asyncio.CancelledError:
            pass


def parse_args():
    default_log = Path("runs") / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + ".jsonl")
    parser = argparse.ArgumentParser(description="Relay device capabilities between browser peers.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--log-file", default=str(default_log))
    parser.add_argument("--ttl", type=float, default=15)
    parser.add_argument("--results-dir", default=str(Path("results")))
    parser.add_argument("--history-dir", default=str(Path("results") / "telemetry-history"))
    parser.add_argument("--history-interval", type=float, default=30)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.ttl <= 0:
        parser.error("--ttl must be greater than zero")
    return args


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(run(parse_args()))
    except KeyboardInterrupt:
        LOG.info("stopped")
