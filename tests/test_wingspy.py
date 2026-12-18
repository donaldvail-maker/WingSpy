import json
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "wingspy"))
import wingspy_data  # noqa: E402

HOME = (37.70, -122.20)
os.environ["BANDWAGON_APP_DATA"] = tempfile.mkdtemp()      # screen settings from tests never touch a real folder


def write(d, aircraft, now=None, home=HOME, messages=1000):
    with open(os.path.join(d, "aircraft.json"), "w") as f:
        json.dump({"now": now or time.time(), "messages": messages, "aircraft": aircraft}, f)
    if home:
        with open(os.path.join(d, "receiver.json"), "w") as f:
            json.dump({"lat": home[0], "lon": home[1]}, f)


class AdsbDataTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_distance_and_bearing(self):
        # one degree of latitude is 60 nautical miles, due north
        self.assertAlmostEqual(wingspy_data.distance_nm(37, -122, 38, -122), 60.0, delta=0.2)
        self.assertAlmostEqual(wingspy_data.bearing_deg(37, -122, 38, -122), 0.0, delta=0.1)
        self.assertAlmostEqual(wingspy_data.bearing_deg(37, -122, 37, -121), 90.0, delta=1.0)

    def test_no_data_says_why(self):
        s = wingspy_data.read(self.d)
        self.assertFalse(s.ok)
        self.assertIn("wingspy-readsb", s.error)

    def test_stale_file_is_flagged(self):
        write(self.d, [], now=time.time() - 120)
        s = wingspy_data.read(self.d)
        self.assertFalse(s.ok)
        self.assertIn("old", s.error)

    def test_parse_and_sort(self):
        write(self.d, [
            {"hex": "a1", "flight": "FAR1  ", "alt_baro": 30000, "lat": HOME[0] + 0.5, "lon": HOME[1], "seen": 1},
            {"hex": "a2", "flight": "NEAR1 ", "alt_baro": 5000, "lat": HOME[0] + 0.1, "lon": HOME[1], "seen": 2},
            {"hex": "a3", "alt_baro": "ground", "seen": 0.5},                      # no position, on the ground
            {"hex": "a4", "flight": "OLD", "alt_baro": 9000, "seen": 300},         # stale: dropped
            {"hex": "~a5", "flight": "TISB", "alt_baro": 7000, "lat": HOME[0], "lon": HOME[1] + 0.2, "seen": 1,
             "squawk": "7700"},
        ])
        s = wingspy_data.read(self.d)
        self.assertTrue(s.ok)
        self.assertEqual(s.home, HOME)
        self.assertEqual(sorted(p.hex for p in s.planes), ["a1", "a2", "a3", "a5"])
        self.assertEqual(s.with_pos, 3)
        by = {p.hex: p for p in s.planes}
        self.assertAlmostEqual(by["a2"].dist, 6.0, delta=0.1)
        self.assertTrue(by["a3"].ground)
        self.assertIsNone(by["a3"].alt)
        self.assertEqual(by["a3"].label(), "A3")                  # no callsign: the hex address
        self.assertEqual(by["a5"].emergency(), "EMERGENCY")
        self.assertEqual([p.hex for p in wingspy_data.sort_planes(s.planes, "distance")], ["a2", "a5", "a1", "a3"])
        self.assertEqual([p.hex for p in wingspy_data.sort_planes(s.planes, "altitude")][:3], ["a1", "a5", "a2"])
        self.assertEqual(wingspy_data.sort_planes(s.planes, "recent")[0].hex, "a3")

    def test_no_location_gives_no_distance(self):
        write(self.d, [{"hex": "b1", "lat": 37.0, "lon": -122.0, "seen": 1}], home=None)
        s = wingspy_data.read(self.d)
        self.assertIsNone(s.home)
        self.assertIsNone(s.planes[0].dist)

    def test_old_position_not_drawn(self):
        write(self.d, [{"hex": "c1", "lat": 37.0, "lon": -122.0, "seen": 1, "seen_pos": 200}])
        self.assertIsNone(wingspy_data.read(self.d).planes[0].lat)


class AdsbScreenTests(unittest.TestCase):
    """The screen starts, draws a radar and table from sample data, takes keys and clicks, and quits with 0."""

    def test_draw_keys_and_quit(self):
        try:
            import pygame
        except ImportError:
            self.skipTest("pygame not installed")
        d = tempfile.mkdtemp()
        try:
            write(d, [{"hex": "a%d" % i, "flight": "T%d" % i, "alt_baro": 1000 * i, "gs": 200, "track": 10 * i,
                       "lat": HOME[0] + 0.05 * i, "lon": HOME[1], "seen": 1} for i in range(30)])
            os.environ["SDL_VIDEODRIVER"] = "dummy"
            wingspy_data.JSON_DIR = d
            import wingspy_main
            pygame.display.init()
            pygame.font.init()
            app = wingspy_main.App(pygame.display.set_mode((wingspy_main.SW, wingspy_main.SH)))
            app.refresh()
            app.draw()
            self.assertEqual(len(app.rows), 30)
            for _ in range(25):
                app.key(pygame.K_DOWN)
            self.assertEqual(app.sel, app.rows[24].hex)
            self.assertGreater(app.top, 0)                          # scrolled to keep the selection in view
            app.key(pygame.K_MINUS)
            self.assertEqual(wingspy_main.RANGES[app.range_i], 100)
            app.key(pygame.K_s)                                     # old letter keys do nothing now
            self.assertEqual(app.sort_i, 0)
            app.key(pygame.K_F4)
            self.assertEqual(wingspy_data.SORTS[app.sort_i], "altitude")
            app.key(pygame.K_F5)
            self.assertFalse(app.labels)
            app.key(pygame.K_F3)                                    # location box: typing, F-key closes it
            self.assertIsNotNone(app.loc)
            app.key(0, "1")
            self.assertTrue(app.loc["text"].endswith("1"))
            app.key(pygame.K_F5)
            self.assertIsNone(app.loc)
            self.assertTrue(app.labels)
            app.draw()                                              # bar entries are clickable
            r, k = next((r, k) for r, k in app.fbar if k == pygame.K_F4)
            app.click(r.centerx, r.centery, 1)
            self.assertEqual(wingspy_data.SORTS[app.sort_i], wingspy_data.SORTS[2 % len(wingspy_data.SORTS)])
            x, y, h = app.dots[0] if app.dots else (0, 0, None)
            app.draw()
            x, y, h = app.dots[0]
            app.click(int(x), int(y), 1)
            self.assertEqual(app.sel, h)
            app.draw()
            self.assertEqual(app.key(pygame.K_ESCAPE), 0)
        finally:
            wingspy_data.JSON_DIR = "/run/wingspy"
            pygame.quit()
            shutil.rmtree(d, ignore_errors=True)


    def test_view_settings_survive_restart(self):
        try:
            import pygame
        except ImportError:
            self.skipTest("pygame not installed")
        d, data = tempfile.mkdtemp(), tempfile.mkdtemp()
        old = os.environ.get("BANDWAGON_APP_DATA")
        try:
            write(d, [])
            os.environ["SDL_VIDEODRIVER"] = "dummy"
            os.environ["BANDWAGON_APP_DATA"] = data
            wingspy_data.JSON_DIR = d
            import wingspy_main
            pygame.display.init()
            pygame.font.init()
            scr = pygame.display.set_mode((wingspy_main.SW, wingspy_main.SH))
            app = wingspy_main.App(scr)
            self.assertEqual(wingspy_main.RANGES[app.range_i], 50)               # defaults with no saved file
            app.key(pygame.K_MINUS)
            app.key(pygame.K_F4)
            app.key(pygame.K_F5)
            app.remember()
            again = wingspy_main.App(scr)                                        # as after a reboot
            self.assertEqual(wingspy_main.RANGES[again.range_i], 100)
            self.assertEqual(wingspy_data.SORTS[again.sort_i], "altitude")
            self.assertFalse(again.labels)
            with open(os.path.join(data, "screen.json"), "w") as f:          # a broken file falls back to defaults
                f.write("{not json")
            self.assertEqual(wingspy_main.RANGES[wingspy_main.App(scr).range_i], 50)
        finally:
            wingspy_data.JSON_DIR = "/run/wingspy"
            if old is None:
                os.environ.pop("BANDWAGON_APP_DATA", None)
            else:
                os.environ["BANDWAGON_APP_DATA"] = old
            pygame.quit()
            shutil.rmtree(d, ignore_errors=True)
            shutil.rmtree(data, ignore_errors=True)


class SysStatsTests(unittest.TestCase):
    def test_cpu_per_core_memory_disk(self):
        try:
            import pygame  # noqa: F401
        except ImportError:
            self.skipTest("pygame not installed")
        import wingspy_main
        d = tempfile.mkdtemp()
        try:
            def stat(c0, c1):
                with open(os.path.join(d, "stat"), "w") as f:
                    f.write("cpu  1 0 1 10 0 0 0 0 0 0\ncpu0 %d 0 0 %d 0 0 0 0 0 0\ncpu1 %d 0 0 %d 0 0 0 0 0 0\n"
                            "intr 1\n" % (c0[0], c0[1], c1[0], c1[1]))
            with open(os.path.join(d, "meminfo"), "w") as f:
                f.write("MemTotal:  473088 kB\nMemFree: 10000 kB\nMemAvailable:  188416 kB\n")
            stat((100, 100), (100, 100))
            st = wingspy_main.SysStats(proc=d, disk=d)
            st.update()
            stat((150, 150), (100, 200))              # core 0: half busy, core 1: idle
            st.update()
            self.assertEqual([round(c) for c in st.cores], [50, 0])
            self.assertEqual(round(st.mem[0]), 278)
            self.assertEqual(round(st.mem[1]), 462)
            self.assertIsNotNone(st.dsk)
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
