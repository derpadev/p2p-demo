#!/usr/bin/env python3
import argparse
import asyncio
import json
import logging
import math
import time
from datetime import datetime, timezone
from pathlib import Path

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
    return False


async def run(args):
    log_path = Path(args.log_file)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    entries = {}
    socket_peers = {}
    log_lock = asyncio.Lock()

    async def append_log(message, peer_id):
        record = {
            **message,
            "received_at": time.time(),
            "from_peer_id": peer_id,
        }
        async with log_lock:
            with log_path.open("a", encoding="utf-8") as output:
                output.write(json.dumps(record, separators=(",", ":")) + "\n")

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

    expiry_task = asyncio.create_task(expire_entries())
    try:
        async with serve(handler, args.host, args.port):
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
