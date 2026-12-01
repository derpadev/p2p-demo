# Capability relay

The relay accepts browser `hello`, `capabilities`, and `decision_log` messages
and broadcasts capability updates to other connected peers. It also sends a
snapshot on hello and removes stale peers after the configured TTL.

Install dependencies from this directory:

```powershell
python -m pip install -r requirements.txt
```

Start it from the project root:

```powershell
python tools\capability-relay\relay.py
```

By default it listens on `0.0.0.0:8787` and appends valid inbound messages to a
timestamped JSONL file under `runs\`. For example:

```powershell
python tools\capability-relay\relay.py --port 8787 --ttl 15 --log-file runs\capabilities.jsonl
```

Allow the relay port through the host firewall when connecting from other
devices. The relay has no authentication; use it only on a trusted test
network.
