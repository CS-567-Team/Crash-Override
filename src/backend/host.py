"""One command that runs a whole remote study from this computer (see HOSTING.md).

    python -m src.backend.main host

Starts the VR page (port 8000), the 2D app (port 8501) and two cloudflared tunnels, writes
the public links to runtime/links.json so each app can send the participant to the other,
checks both links from the internet, and prints them. Ctrl+C stops everything.
Logs from the four programs go to runtime/logs/."""

import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from .links import participant_link, write_links

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TUNNEL_URL = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")
PORTS = {"vr": 8000, "2d": 8501}


def find_cloudflared() -> str:
    for name in ("cloudflared.exe", "cloudflared"):
        if (PROJECT_ROOT / name).is_file():
            return str(PROJECT_ROOT / name)
    found = shutil.which("cloudflared")
    if found:
        return found
    raise RuntimeError("cloudflared not found. Download it into the repository folder (HOSTING.md, step 1).")


def port_in_use(port: int) -> bool:
    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", port)) == 0


def start(command: list[str], log: Path, on_line=None) -> subprocess.Popen:
    """Run a program in the background, copying its output to a log file."""
    process = subprocess.Popen(command, cwd=PROJECT_ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding="utf-8", errors="replace", bufsize=1)

    def pump():
        with log.open("a", encoding="utf-8") as stream:
            for line in process.stdout:
                stream.write(line)
                stream.flush()
                if on_line:
                    on_line(line)

    threading.Thread(target=pump, daemon=True).start()
    return process


def tunnel(cloudflared: str, port: int, log: Path) -> tuple[subprocess.Popen, dict]:
    found = {}

    def on_line(line):
        match = TUNNEL_URL.search(line)
        if match and "url" not in found:
            found["url"] = match.group(0)

    process = start([cloudflared, "tunnel", "--no-autoupdate", "--url", f"http://localhost:{port}"], log, on_line)
    return process, found


def reachable(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            return response.status == 200
    except OSError:
        return False


def pause(seconds: float) -> None:
    time.sleep(seconds)


def wait_until(check, seconds: float) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if check():
            return True
        pause(1)
    return False


def host(runtime: Path, cloudflared: str | None = None, check_seconds: float = 90) -> None:
    runtime = Path(runtime).resolve()
    busy = [f"{port}" for port in PORTS.values() if port_in_use(port)]
    if busy:
        raise RuntimeError(f"Port {' and '.join(busy)} is already in use: an old copy is still running. "
                           "Close its window, or see 'If something goes wrong' in HOSTING.md.")
    cloudflared = cloudflared or find_cloudflared()
    logs = runtime / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (runtime / "links.json").unlink(missing_ok=True)  # never point people at old links

    python = sys.executable
    processes = {
        "VR page": start([python, "-m", "src.backend.main", "serve", "--port", str(PORTS["vr"]),
                          "--runtime", str(runtime)], logs / "vr.log"),
        "2D app": start([python, "-m", "streamlit", "run", "src/frontend/app_2d.py",
                         "--server.headless", "true", "--server.port", str(PORTS["2d"]),
                         "--server.enableCORS", "false", "--server.enableXsrfProtection", "false",
                         "--browser.gatherUsageStats", "false"], logs / "2d.log"),
    }
    vr_tunnel, vr_found = tunnel(cloudflared, PORTS["vr"], logs / "tunnel-vr.log")
    d2_tunnel, d2_found = tunnel(cloudflared, PORTS["2d"], logs / "tunnel-2d.log")
    processes.update({"VR tunnel": vr_tunnel, "2D tunnel": d2_tunnel})

    try:
        print("Starting the VR page, the 2D app and two tunnels...")
        if not wait_until(lambda: "url" in vr_found and "url" in d2_found, 60):
            raise RuntimeError("The tunnels did not give a link within a minute. "
                               f"Check your internet, then look in {logs} (tunnel-*.log).")
        links = {"2d": d2_found["url"], "vr": vr_found["url"]}
        write_links(runtime, links)

        print("Checking both links from the internet (up to a minute and a half)...")
        ok_2d = wait_until(lambda: reachable(links["2d"] + "/_stcore/health"), check_seconds)
        ok_vr = wait_until(lambda: reachable(links["vr"] + "/api/trials"), check_seconds)
        print()
        print(f"  2D link: {links['2d']}   {'OK' if ok_2d else 'NOT WORKING YET'}")
        print(f"  VR link: {links['vr']}   {'OK' if ok_vr else 'NOT WORKING YET'}")
        print()
        print("Paste these two lines over the top two lines of the sign-up Apps Script, then Save:")
        print(f"  const LINK_2D = '{links['2d']}';")
        print(f"  const LINK_VR = '{links['vr']}';")
        print()
        print(f"Test link (p99, not a real participant): {participant_link(links['2d'], 'p99')}")
        if not (ok_2d and ok_vr):
            print("\nA link is not answering yet. Wait a minute and open it on your phone; "
                  f"if it still fails, press Ctrl+C and run this again. Logs: {logs}")
        print("\nRunning. Leave this window open. Decisions save to "
              f"{runtime / 'decisions.jsonl'}. Press Ctrl+C to stop everything.")

        while True:
            for name, process in processes.items():
                if process.poll() is not None:
                    raise RuntimeError(f"The {name} stopped, so the study links no longer work. "
                                       f"Look in {logs}, then run this command again "
                                       "(the links will change: update the Apps Script).")
            pause(2)
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        (runtime / "links.json").unlink(missing_ok=True)
        for process in processes.values():
            if process.poll() is None:
                process.terminate()
        for process in processes.values():
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
        print("Stopped. The links no longer work.")
