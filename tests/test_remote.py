"""Remote, unattended sessions: emailed links with the ID, hand-over between 2D and VR,
and the `host` command that starts everything (with a stand-in for cloudflared)."""

import json
import socket
import sys
import tempfile
import threading
import unittest
import urllib.request
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from src.backend import host as host_module
from src.backend.links import participant_link, read_links, write_links
from src.backend.server import Handler

ROOT = Path(__file__).resolve().parents[1]
LINKS = {"2d": "https://two-d.trycloudflare.com", "vr": "https://vr-page.trycloudflare.com/"}


class LinksTests(unittest.TestCase):

    def test_round_trip_and_participant_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(read_links(Path(tmp)), {})
            write_links(Path(tmp), LINKS)
            links = read_links(Path(tmp))
        self.assertEqual(links["vr"], "https://vr-page.trycloudflare.com")
        self.assertEqual(participant_link(links["2d"], "p03"), "https://two-d.trycloudflare.com/?pid=p03")

    def test_tunnel_url_pattern_ignores_api_host(self):
        line = "failed to request quick Tunnel: Post https://api.trycloudflare.com/tunnel"
        self.assertIsNone(host_module.TUNNEL_URL.search(line))
        line = "INF |  https://calm-river-words.trycloudflare.com                    |"
        self.assertEqual(host_module.TUNNEL_URL.search(line).group(0), "https://calm-river-words.trycloudflare.com")


class LinksRouteTests(unittest.TestCase):

    def test_server_shares_links_with_headset(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, runtime=Path(tmp)))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            url = f"http://127.0.0.1:{server.server_address[1]}/api/links"
            try:
                with urllib.request.urlopen(url) as response:
                    self.assertEqual(json.loads(response.read()), {})
                write_links(Path(tmp), LINKS)
                with urllib.request.urlopen(url) as response:
                    self.assertEqual(json.loads(response.read())["2d"], LINKS["2d"])
            finally:
                server.shutdown()
                server.server_close()


class App2DTests(unittest.TestCase):
    """Runs the real Streamlit page against the repository's runtime folder."""

    def run_app(self, pid, links=None, done=()):
        from streamlit.testing.v1 import AppTest
        runtime = ROOT / "runtime"
        saved = {name: (runtime / name).read_bytes() if (runtime / name).exists() else None
                 for name in ("links.json", "decisions.jsonl")}
        try:
            (runtime / "links.json").unlink(missing_ok=True)
            (runtime / "decisions.jsonl").unlink(missing_ok=True)
            if links:
                write_links(runtime, links)
            if done:
                from src.backend.experiment.plan import session_plan
                plan = {t["cache_id"]: t for t in session_plan(pid, runtime)}
                with (runtime / "decisions.jsonl").open("w", encoding="utf-8") as stream:
                    for cache_id in plan:
                        if plan[cache_id]["display"] in done:
                            stream.write(json.dumps({"participant_id": pid, "cache_id": cache_id}) + "\n")
            app = AppTest.from_file(str(ROOT / "src/frontend/app_2d.py"), default_timeout=30)
            app.query_params["pid"] = pid
            return app.run()
        finally:
            for name, data in saved.items():
                if data is None:
                    (runtime / name).unlink(missing_ok=True)
                else:
                    (runtime / name).write_bytes(data)

    def text(self, app):
        return " ".join(str(e.value) for kind in ("title", "markdown", "success", "code", "caption")
                        for e in getattr(app, kind))

    def test_id_from_link_is_filled_in(self):
        app = self.run_app("p03")
        self.assertEqual(app.sidebar.text_input[0].value, "p03")
        self.assertIn("Welcome", self.text(app))

    def test_laptop_done_sends_them_to_vr_link_with_id(self):
        app = self.run_app("p03", LINKS, done=("2d",))
        self.assertIn("Laptop part complete", self.text(app))
        self.assertIn("https://vr-page.trycloudflare.com/?pid=p03", self.text(app))

    def test_finished_remote_participant_has_nothing_to_send(self):
        app = self.run_app("p04", LINKS, done=("2d", "xr"))
        self.assertIn("nothing to send", self.text(app))


class HostCommandTests(unittest.TestCase):

    def test_host_starts_everything_writes_links_and_cleans_up(self):
        for port in host_module.PORTS.values():
            with socket.socket() as sock:
                if sock.connect_ex(("127.0.0.1", port)) == 0:
                    self.skipTest(f"port {port} busy")
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp)
            fake = runtime / "fake_cloudflared.py"
            # Prints a link like cloudflared does, then stays running.
            fake.write_text("import sys, time\nport = sys.argv[-1].rsplit(':', 1)[1]\n"
                            "print(f'INF |  https://fake-{port}.trycloudflare.com  |', flush=True)\n"
                            "time.sleep(600)\n")
            wrapper = runtime / "cloudflared"
            wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {fake} \"$@\"\n")
            wrapper.chmod(0o755)
            seen = {}

            def stop_after_links(seconds):
                seen.update(read_links(runtime))
                raise KeyboardInterrupt

            def quick_wait(check, seconds):
                for _ in range(100):
                    if check():
                        return True
                    threading.Event().wait(0.1)
                return False

            with mock.patch.object(host_module, "pause", side_effect=stop_after_links), \
                 mock.patch.object(host_module, "wait_until", side_effect=quick_wait):
                host_module.host(runtime, cloudflared=str(wrapper))
            self.assertEqual(seen, {"2d": "https://fake-8501.trycloudflare.com",
                                    "vr": "https://fake-8000.trycloudflare.com"})
            self.assertFalse((runtime / "links.json").exists(), "old links must not outlive the tunnels")


if __name__ == "__main__":
    unittest.main()
