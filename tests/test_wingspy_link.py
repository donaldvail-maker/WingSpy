import asyncio
import base64
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "wingspy"))
import wingspy_link  # noqa: E402


class Client:
    """Minimal masked-frame WebSocket client, enough to talk to wingspy_link."""

    async def open(self, port, path="/ws"):
        self.r, self.w = await asyncio.open_connection("127.0.0.1", port)
        key = base64.b64encode(os.urandom(16)).decode()
        self.w.write(("GET %s HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path, key)).encode())
        head = await self.r.readuntil(b"\r\n\r\n")
        return head.split(b"\r\n")[0]

    async def send(self, obj):
        data = json.dumps(obj).encode()
        mask = os.urandom(4)
        n = len(data)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + n.to_bytes(2, "big"))
        self.w.write(head + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(data)))
        await self.w.drain()

    async def recv(self):
        while True:
            h = await self.r.readexactly(2)
            op, n = h[0] & 0x0F, h[1] & 0x7F
            if n == 126:
                n = int.from_bytes(await self.r.readexactly(2), "big")
            elif n == 127:
                n = int.from_bytes(await self.r.readexactly(8), "big")
            data = await self.r.readexactly(n)
            if op == 8:
                return None
            if op == 1:
                return json.loads(data)

    def close(self):
        self.w.close()


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.jdir = os.path.join(self.d, "json")
        os.makedirs(self.jdir)
        with open(os.path.join(self.jdir, "aircraft.json"), "w") as f:
            json.dump({"now": time.time() + 3600, "messages": 42, "aircraft": [
                {"hex": "abc123", "flight": "TEST1 ", "alt_baro": 12000, "lat": 37.8, "lon": -122.2, "seen": 1,
                 "squawk": "7700"}]}, f)
        with open(os.path.join(self.jdir, "receiver.json"), "w") as f:
            json.dump({"lat": 37.7, "lon": -122.2}, f)
        self.ctl = os.path.join(self.d, "ctl.sock")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def run_with_server(self, body):
        async def main():
            link = wingspy_link.Link(data_dir=self.d, json_dir=self.jdir)
            srv = await asyncio.start_server(link.handle, "127.0.0.1", 0)
            csrv = await asyncio.start_unix_server(link.control, path=self.ctl)
            port = srv.sockets[0].getsockname()[1]
            try:
                return await asyncio.wait_for(body(link, port), 20)
            finally:
                srv.close()
                csrv.close()
        return asyncio.run(main())

    async def ctl_req(self, op):
        return await asyncio.get_running_loop().run_in_executor(None, wingspy_link.control_request, op, self.ctl)

    def test_not_ws_is_404(self):
        async def body(link, port):
            c = Client()
            first = await c.open(port, "/other")
            c.close()
            return first
        self.assertIn(b"404", self.run_with_server(body))

    def test_pair_hello_planes_push_and_forget(self):
        async def body(link, port):
            out = {}
            code = (await self.ctl_req("newcode"))
            out["url"] = code["url"]
            c = Client()
            self.assertIn(b"101", await c.open(port))
            await c.send({"op": "pair", "code": code["code"].lower(), "name": "Test phone", "id": 1})
            paired = await c.recv()
            c.close()
            token = paired["token"]
            out["paired"] = paired
            # the code is single use
            c = Client()
            await c.open(port)
            await c.send({"op": "pair", "code": code["code"], "id": 2})
            out["reuse"] = await c.recv()
            c.close()
            # login and data
            c = Client()
            await c.open(port)
            await c.send({"op": "hello", "token": token, "client": "test", "id": 3})
            out["hello"] = await c.recv()
            await c.send({"op": "planes", "id": 4})
            out["planes"] = await c.recv()
            await c.send({"op": "rate", "s": 7, "id": 5})
            out["badrate"] = await c.recv()
            await c.send({"op": "frobnicate", "id": 6})
            out["unknown"] = await c.recv()
            out["push"] = await c.recv()                          # pushed within ~1 s
            out["list"] = await self.ctl_req("list")
            out["forget"] = await self.ctl_req("forget")
            c.close()
            # token no longer works
            c = Client()
            await c.open(port)
            await c.send({"op": "hello", "token": token, "id": 7})
            out["after"] = await c.recv()
            c.close()
            return out
        o = self.run_with_server(body)
        self.assertTrue(o["url"].startswith("adsbterm://pair?code="))
        self.assertEqual(o["paired"]["op"], "paired")
        self.assertEqual(len(o["paired"]["token"]), 43)
        self.assertIn("bad or expired", o["reuse"]["error"])
        self.assertTrue(o["hello"]["ok"])
        self.assertEqual(o["hello"]["re"], 3)
        self.assertEqual(o["hello"]["home"], {"lat": 37.7, "lon": -122.2})
        p = o["planes"]["planes"][0]
        self.assertEqual((p["hex"], p["flight"], p["alt"], p["emergency"]), ("abc123", "TEST1", 12000, "EMERGENCY"))
        self.assertAlmostEqual(p["dist"], 6.0, delta=0.1)
        self.assertIn("error", o["badrate"])
        self.assertEqual(o["unknown"]["error"], "unknown op")
        self.assertEqual((o["push"]["op"], o["push"]["type"]), ("event", "planes"))
        self.assertEqual(o["list"]["phones"][0]["name"], "Test phone")
        self.assertEqual(o["forget"]["forgot"], 1)
        self.assertEqual(o["after"]["error"], "not paired")
        # only the hash is on disk
        with open(os.path.join(self.d, "tokens.json")) as f:
            self.assertNotIn(o["paired"]["token"], f.read())

    def test_set_location_writes_file_and_apply_updates_settings(self):
        async def body(link, port):
            code = await self.ctl_req("newcode")
            c = Client()
            await c.open(port)
            await c.send({"op": "pair", "code": code["code"], "name": "Don's iPhone", "id": 1})
            token = (await c.recv())["token"]
            c.close()
            c = Client()
            await c.open(port)
            await c.send({"op": "hello", "token": token, "id": 2})
            hello = await c.recv()
            out = {"hello": hello}
            await c.send({"op": "set_location", "lat": "abc", "lon": 1, "id": 3})
            out["bad"] = await c.recv()
            await c.send({"op": "set_location", "lat": 95, "lon": 1, "id": 4})
            out["range"] = await c.recv()
            await c.send({"op": "set_location", "lat": 36.123456, "lon": -119.98765, "id": 5})
            out["ok"] = await c.recv()
            c.close()
            return out
        o = self.run_with_server(body)
        self.assertTrue(o["hello"]["can_set_location"])
        self.assertIn("numbers", o["bad"]["error"])
        self.assertIn("range", o["range"]["error"])
        self.assertEqual((o["ok"]["lat"], o["ok"]["lon"], o["ok"]["pending"]), (36.1235, -119.9877, True))
        loc = os.path.join(self.d, "location.json")
        with open(loc) as f:
            d = json.load(f)
        self.assertEqual((d["lat"], d["lon"], d["by"]), (36.1235, -119.9877, "Don's iPhone"))
        # the root helper puts it into the decoder settings (test paths: no restart)
        conf = os.path.join(self.d, "wingspy-readsb")
        with open(conf, "w") as f:
            f.write('WINGSPY_SERIAL="1090"\nWINGSPY_LOCATION=""\nWINGSPY_EXTRA="--quiet"\n')
        import subprocess
        helper = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "wingspy", "wingspy-apply-location")
        r = subprocess.run([sys.executable, helper, loc, conf], capture_output=True, text=True)
        self.assertIn("location set", r.stdout)
        with open(conf) as f:
            text = f.read()
        self.assertIn('WINGSPY_LOCATION="--lat 36.1235 --lon -119.9877"', text)
        self.assertIn('WINGSPY_SERIAL="1090"', text)
        r = subprocess.run([sys.executable, helper, loc, conf], capture_output=True, text=True)
        self.assertIn("unchanged", r.stdout)

    def test_set_location_from_screen_over_control_socket(self):
        async def body(link, port):
            run = asyncio.get_running_loop().run_in_executor
            bad = await run(None, lambda: wingspy_link.control_request("set_location", self.ctl, lat=99, lon=1))
            ok = await run(None, lambda: wingspy_link.control_request("set_location", self.ctl, lat=36.75, lon=-119.77))
            return bad, ok
        bad, ok = self.run_with_server(body)
        self.assertFalse(bad["ok"])
        self.assertIn("range", bad["error"])
        self.assertTrue(ok["ok"])
        with open(os.path.join(self.d, "location.json")) as f:
            d = json.load(f)
        self.assertEqual((d["lat"], d["lon"], d["by"]), (36.75, -119.77, "Pi screen"))

    def test_lockout_after_five_bad_tries(self):
        async def body(link, port):
            for i in range(5):
                c = Client()
                await c.open(port)
                await c.send({"op": "hello", "token": "nope", "id": i})
                await c.recv()
                c.close()
            c = Client()
            await c.open(port)
            await c.send({"op": "pair", "code": "ANYTHING", "id": 9})
            r = await c.recv()
            c.close()
            return r
        self.assertIn("too many tries", self.run_with_server(body)["error"])

    def test_must_log_in_first(self):
        async def body(link, port):
            c = Client()
            await c.open(port)
            await c.send({"op": "planes", "id": 1})
            r = await c.recv()
            c.close()
            return r
        self.assertEqual(self.run_with_server(body)["error"], "log in first")


if __name__ == "__main__":
    unittest.main()
