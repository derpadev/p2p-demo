#!/usr/bin/env python3
import argparse
import asyncio
import json
import logging
import platform
import socket
import sys
import time

import psutil
from websockets.asyncio.server import serve


LOG = logging.getLogger("device-agent")


def static_specs(label):
    return {
        "deviceLabel": label,
        "platform": platform.platform(),
        "cpuCountLogical": psutil.cpu_count(logical=True) or 0,
        "cpuCountPhysical": psutil.cpu_count(logical=False) or 0,
        "memTotalBytes": psutil.virtual_memory().total,
    }


def battery_specs():
    try:
        battery = psutil.sensors_battery()
    except (AttributeError, NotImplementedError, OSError):
        battery = None
    if battery is None:
        return None, None
    percent = battery.percent
    return (float(percent) if percent is not None else None, bool(battery.power_plugged))


async def run(args):
    psutil.cpu_percent(interval=None)
    static = static_specs(args.label)
    previous_io = psutil.net_io_counters()
    previous_time = time.monotonic()
    clients = set()
    latest = None
    latest_ready = asyncio.Event()

    def sample():
        nonlocal previous_io, previous_time
        now = time.monotonic()
        counters = psutil.net_io_counters()
        elapsed = max(now - previous_time, 1e-9)
        net_up = max(0, counters.bytes_sent - previous_io.bytes_sent) / elapsed
        net_down = max(0, counters.bytes_recv - previous_io.bytes_recv) / elapsed
        previous_io, previous_time = counters, now
        battery_percent, power_plugged = battery_specs()
        return {
            "type": "device_specs",
            "v": 1,
            "ts": round(time.time() * 1000),
            "static": static,
            "dynamic": {
                "cpuPercent": max(0.0, float(psutil.cpu_percent(interval=None))),
                "memAvailableBytes": psutil.virtual_memory().available,
                "netUpBps": net_up,
                "netDownBps": net_down,
                "batteryPercent": battery_percent,
                "powerPlugged": power_plugged,
            },
        }

    async def send_latest(connection):
        await latest_ready.wait()
        if latest is not None:
            await connection.send(json.dumps(latest, separators=(",", ":")))

    async def handler(connection):
        origin = connection.request.headers.get("Origin", "")
        LOG.info("connected origin=%s remote=%s", origin or "<none>", connection.remote_address)
        clients.add(connection)
        try:
            await send_latest(connection)
            await connection.wait_closed()
        finally:
            clients.discard(connection)
            LOG.info("disconnected origin=%s remote=%s", origin or "<none>", connection.remote_address)

    async def sampling_loop():
        nonlocal latest
        while True:
            await asyncio.sleep(args.interval)
            latest = sample()
            latest_ready.set()
            payload = json.dumps(latest, separators=(",", ":"))
            targets = tuple(clients)
            if targets:
                results = await asyncio.gather(
                    *(client.send(payload) for client in targets),
                    return_exceptions=True,
                )
                for client, result in zip(targets, results):
                    if isinstance(result, Exception):
                        clients.discard(client)

    allowed_origins = args.allowed_origin
    LOG.info("allowed origins: %s", ", ".join(allowed_origins))
    sampler = asyncio.create_task(sampling_loop())
    try:
        async with serve(
            handler,
            "127.0.0.1",
            args.port,
            origins=allowed_origins,
        ):
            LOG.info("device agent listening on ws://127.0.0.1:%s", args.port)
            await asyncio.Future()
    finally:
        sampler.cancel()
        try:
            await sampler
        except asyncio.CancelledError:
            pass


def parse_args():
    parser = argparse.ArgumentParser(description="Serve local device capabilities over WebSocket.")
    parser.add_argument("--host", default="127.0.0.1", choices=("127.0.0.1",))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--label", default=socket.gethostname())
    parser.add_argument(
        "--allowed-origin",
        action="append",
        default=None,
        help="Allowed browser Origin (repeatable).",
    )
    args = parser.parse_args()
    if args.interval <= 0:
        parser.error("--interval must be greater than zero")
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.allowed_origin is None:
        args.allowed_origin = [
            "http://localhost:5173",
            "https://localhost:5173",
            "http://localhost:8080",
            "https://localhost:8080",
            "http://127.0.0.1:8080",
            "https://127.0.0.1:8080",
        ]
    return args


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stdout)
    try:
        asyncio.run(run(parse_args()))
    except KeyboardInterrupt:
        LOG.info("stopped")
