"""Retention policies and log rotation. Author: Claude (Claude Code on AI2)."""
import gzip
import os
import sqlite3
import sys
import tempfile
import time
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "live"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import retention                                  # noqa: E402
import rotate_logs                                # noqa: E402
from world.records import Records                 # noqa: E402


class Config(unittest.TestCase):
    def setUp(self):
        self.old = os.environ.pop("NINA_RETENTION", None)

    def tearDown(self):
        os.environ.pop("NINA_RETENTION", None)
        if self.old is not None:
            os.environ["NINA_RETENTION"] = self.old

    def test_defaults_are_todays_behaviour(self):
        self.assertEqual(retention.config(), {"identity_s": 86400, "claims_days": 30, "log_days": 7})

    def test_override_and_bad_values(self):
        os.environ["NINA_RETENTION"] = '{"identity_s": 3600, "claims_days": 0, "log_days": "x"}'
        self.assertEqual(retention.config(), {"identity_s": 3600, "claims_days": 30, "log_days": 7})


class Purge(unittest.TestCase):
    def test_identity_and_claim_limits_are_separate(self):
        with tempfile.TemporaryDirectory() as d:
            r = Records(os.path.join(d, "w.db"))
            now = time.time()
            r.db.execute("INSERT INTO evidence(at, expires_at, interaction, screen, source, name, strength) VALUES (?,?,?,?,?,?,?)",
                         (now - 7200, now, "i", "s", "voice", "alex", 0.9))
            r.db.execute("INSERT INTO claim(at, interaction, screen, statement) VALUES (?,?,?,?)", (now - 3 * 86400, "i", "s", "old unconfirmed"))
            r.db.execute("INSERT INTO claim(at, interaction, screen, statement, details) VALUES (?,?,?,?,?)", (now - 90 * 86400, "i", "s", "kept", '{"promoted": 1}'))
            r.db.commit()
            os.environ["NINA_RETENTION"] = '{"identity_s": 3600, "claims_days": 2}'
            try:
                r.purge()
            finally:
                del os.environ["NINA_RETENTION"]
            self.assertEqual(r.db.execute("SELECT count(*) FROM evidence").fetchone()[0], 0)
            self.assertEqual([x[0] for x in r.db.execute("SELECT statement FROM claim")], ["kept"])
            r.close()


class Rotate(unittest.TestCase):
    def test_dry_run_changes_nothing_then_rotate_then_prune(self):
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "server.log")
            open(log, "w").write("line\n" * 300000)
            before = os.path.getsize(log)
            rotate_logs.main(["--min-mb", "0.1", log])
            self.assertEqual(os.path.getsize(log), before)
            self.assertEqual(os.listdir(d), ["server.log"])
            rotate_logs.main(["--rotate", "--min-mb", "0.1", log])
            self.assertEqual(os.path.getsize(log), 0)
            (arch,) = [n for n in os.listdir(d) if n.endswith(".gz")]
            self.assertEqual(gzip.open(os.path.join(d, arch)).read().count(b"line"), 300000)
            self.assertEqual(oct(os.stat(os.path.join(d, arch)).st_mode & 0o777), "0o600")
            old = os.path.join(d, "server.log.20200101-000000.gz")
            open(old, "wb").write(b"x")
            rotate_logs.main(["--min-mb", "0.1", log])                  # dry run keeps old archive
            self.assertTrue(os.path.exists(old))
            rotate_logs.main(["--prune", "--min-mb", "99", log])
            self.assertFalse(os.path.exists(old))
            self.assertTrue(os.path.exists(os.path.join(d, arch)))      # recent archive and live log untouched
            self.assertTrue(os.path.exists(log))


if __name__ == "__main__":
    unittest.main()
