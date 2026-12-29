"""Run a Cloudflare Quick Tunnel and allow its temporary HTTPS origin only while active."""
import fcntl
import os
from pathlib import Path
import re
import signal
import subprocess
import sys

from access import STATE


def run():
    os.umask(0o077)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    origin = STATE / "public-origin"
    port = int(os.getenv("CRYSTALFLOW_PORT", "8766"))
    if os.environ.get("CRYSTALFLOW_ORIGIN"):
        sys.exit("Unset the fixed CRYSTALFLOW_ORIGIN before using a temporary tunnel.")
    with (STATE / "tunnel.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        origin.unlink(missing_ok=True)
        command = [os.getenv("CLOUDFLARED", "cloudflared"), "tunnel", "--no-autoupdate",
                   "--protocol", os.getenv("CRYSTALFLOW_PROTOCOL", "http2"),
                   "--url", f"http://127.0.0.1:{port}"]
        child = subprocess.Popen(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        signal.signal(signal.SIGTERM, lambda *_: child.terminate())
        try:
            for line in child.stdout:
                match = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com\b", line)
                if match:
                    tmp = origin.with_suffix(".tmp")
                    tmp.write_text(match[0] + "\n", encoding="ascii")
                    tmp.replace(origin)
                print(line.rstrip(), flush=True)
            return child.wait()
        finally:
            origin.unlink(missing_ok=True)
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=15)


if __name__ == "__main__":
    sys.exit(run())
