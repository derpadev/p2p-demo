# Device capability agent

The agent reports device-wide CPU, memory, network throughput, and battery stats
to browser tabs on the same device. It binds only to `127.0.0.1`; browser
origins must be explicitly allowed.

Install dependencies from this directory:

```powershell
python -m pip install -r requirements.txt
```

Start it with:

```powershell
python device_agent.py
```

By default, the agent listens on `ws://127.0.0.1:8765` and allows
`http://localhost:5173`, `https://localhost:5173`, and this repo's demo
origins `http://localhost:8080` and `https://localhost:8080`. Add another
allowed origin with `--allowed-origin http://192.168.1.20:8080`. Use `--label`
to choose a device label and `--interval` to change the sampling interval in
seconds.

Some browsers, particularly Safari, may block an HTTPS page from opening
`ws://localhost`. Chrome and Firefox generally treat localhost as a secure
origin. Use HTTPS/WSS or a browser that permits the localhost connection if
the browser blocks it.
