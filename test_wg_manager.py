"""Run with: python3 -m unittest   (needs wg and qrencode, but no root)"""

import contextlib
import importlib.util
import io
import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "wg_manager", Path(__file__).with_name("wg-manager.py"))
wgm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wgm)


class WgManagerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def run_cmd(self, *args, rc=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("sys.stdin", io.StringIO()):
            result = wgm.main(["-d", str(self.dir), *args])
        self.assertEqual(result, rc, err.getvalue())
        return out.getvalue() if rc == 0 else err.getvalue()

    def init(self, *args):
        self.run_cmd("init", "--ipv4", "10.9.0.0/24", "--ipv6", "fd00:1::1/64",
                     "--endpoint", "vpn.example.org", *args)

    def state(self):
        return json.loads((self.dir / wgm.STATE_NAME).read_text())

    def conf(self):
        return (self.dir / "wg0.conf").read_text()

    def test_dual_stack(self):
        self.init()
        self.run_cmd("create", "--name", "phone")
        client = self.state()["clients"][0]
        server_conf, client_conf = self.conf(), self.run_cmd("clientconfig", "--name", "phone")
        self.assertIn("Address = 10.9.0.1/24, fd00:1::1/64\n", server_conf)
        self.assertIn("AllowedIPs = 10.9.0.2/32, fd00:1::2/128\n", server_conf)
        self.assertIn(f"PublicKey = {wgm.pubkey(client['private_key'])}\n", server_conf)
        self.assertNotIn(client["private_key"], server_conf)
        self.assertIn("Address = 10.9.0.2/24, fd00:1::2/64\n", client_conf)
        self.assertIn("AllowedIPs = 0.0.0.0/0, ::/0\n", client_conf)
        self.assertIn("Endpoint = vpn.example.org:51820\n", client_conf)
        psk = f"PresharedKey = {client['preshared_key']}\n"
        self.assertIn(psk, server_conf)
        self.assertIn(psk, client_conf)

    def test_single_stack(self):
        self.init("--ipv6", "none")
        self.run_cmd("create", "--name", "a")
        self.assertIn("AllowedIPs = 0.0.0.0/0\n", self.run_cmd("clientconfig", "--name", "a"))

    def test_replace_keeps_addresses(self):
        self.init()
        for name in "abc":
            self.run_cmd("create", "--name", name)
        old = self.state()["clients"][1]
        self.run_cmd("replace", "--name", "b")
        new = self.state()["clients"][1]
        self.assertEqual(old["addresses"], new["addresses"])
        self.assertNotEqual(old["private_key"], new["private_key"])
        self.assertNotEqual(old["preshared_key"], new["preshared_key"])

    def test_remove_frees_address(self):
        self.init()
        for name in "abc":
            self.run_cmd("create", "--name", name)
        self.run_cmd("remove", "--name", "b")
        self.assertNotIn("10.9.0.3/32", self.conf())
        self.run_cmd("create", "--name", "d")
        self.assertEqual(self.state()["clients"][-1]["addresses"], ["10.9.0.3", "fd00:1::3"])

    def test_pool_exhausted(self):
        self.init("--ipv4", "10.9.0.1/30")
        self.run_cmd("create", "--name", "a")
        before = self.state()
        self.assertIn("No free address", self.run_cmd("create", "--name", "b", rc=1))
        self.assertEqual(before, self.state())

    def test_client_without_psk(self):
        self.init()
        self.run_cmd("create", "--name", "a")
        state = self.state()
        state["clients"][0]["preshared_key"] = None
        (self.dir / wgm.STATE_NAME).write_text(json.dumps(state))
        self.run_cmd("generate")
        self.assertNotIn("PresharedKey", self.conf())
        self.assertIn("NO", self.run_cmd("list"))

    def test_client_overrides(self):
        self.init("--dns", "192.0.2.53")
        for name in ("default", "own", "empty"):
            self.run_cmd("create", "--name", name)

        def change(index, **values):
            state = self.state()
            state["clients"][index].update(values)
            (self.dir / wgm.STATE_NAME).write_text(json.dumps(state))

        change(1, dns=["192.0.2.54"], allowed_ips=["10.9.0.0/24"], persistent_keepalive=25)
        change(2, dns=[])
        self.run_cmd("replace", "--name", "own")  # must keep the overrides
        default, own, empty = (self.run_cmd("clientconfig", "--name", n)
                               for n in ("default", "own", "empty"))
        self.assertIn("DNS = 192.0.2.53\n", default)
        self.assertNotIn("PersistentKeepalive", default)
        self.assertIn("DNS = 192.0.2.54\n", own)
        self.assertIn("AllowedIPs = 10.9.0.0/24\n", own)
        self.assertIn("PersistentKeepalive = 25\n", own)
        self.assertNotIn("DNS", empty)
        self.assertIn("AllowedIPs = 0.0.0.0/0, ::/0\n", empty)

        change(2, dns="192.0.2.53")
        self.assertIn("must be a list", self.run_cmd("clientconfig", "--name", "empty", rc=1))
        change(2, dns=[], allowed_ips=[])
        self.assertIn("must not be empty", self.run_cmd("clientconfig", "--name", "empty", rc=1))

    def test_create_with_overrides(self):
        self.init("--dns", "192.0.2.53")
        self.run_cmd("create", "--name", "plain")
        self.run_cmd("create", "--name", "own", "--dns", "", "--persistent-keepalive", "25",
                     "--allowed-ips", "10.9.0.0/24, fd00:1::/64")
        plain, own = self.state()["clients"]
        self.assertFalse({"dns", "allowed_ips", "persistent_keepalive"} & set(plain))
        self.assertEqual(own["dns"], [])
        conf = self.run_cmd("clientconfig", "--name", "own")
        self.assertNotIn("DNS", conf)
        self.assertIn("AllowedIPs = 10.9.0.0/24, fd00:1::/64\n", conf)
        self.assertIn("PersistentKeepalive = 25\n", conf)
        for option, value in (("--allowed-ips", ""), ("--allowed-ips", "x"),
                              ("--persistent-keepalive", "-1"), ("--dns", "a b")):
            self.run_cmd("create", "--name", "bad", f"{option}={value}", rc=1)
        self.assertEqual(len(self.state()["clients"]), 2)

    def test_client_extra(self):
        self.init()
        self.run_cmd("create", "--name", "a")
        self.run_cmd("create", "--name", "b")
        state = self.state()
        path = self.dir / wgm.STATE_NAME
        state["clients"][0]["extra"] = ["PostUp = ip route add 192.0.2.0/24 dev %i"]
        path.write_text(json.dumps(state))
        self.run_cmd("replace", "--name", "a")
        interface, peer = self.run_cmd("clientconfig", "--name", "a").split("[Peer]")
        self.assertIn("PostUp = ip route add 192.0.2.0/24 dev %i\n", interface)
        self.assertNotIn("PostUp", self.run_cmd("clientconfig", "--name", "b"))
        self.assertNotIn("PostUp", self.conf())
        for bad in ("PostUp = x", ["no setting"], ["PostUp = x\n[Peer]"], [1]):
            state["clients"][0]["extra"] = bad
            path.write_text(json.dumps(state))
            self.assertIn("must be a list of lines",
                          self.run_cmd("clientconfig", "--name", "a", rc=1))

    def test_files_are_private(self):
        self.init()
        self.run_cmd("create", "--name", "a")
        self.run_cmd("clientconfig", "--name", "a", "-o", str(self.dir / "a.conf"))
        self.run_cmd("qr", "--name", "a", "-o", str(self.dir / "a.png"))
        self.assertTrue((self.dir / "a.png").read_bytes().startswith(b"\x89PNG"))
        files = list(self.dir.iterdir())
        self.assertEqual(len(files), 5)
        for path in files:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, path)

    def test_foreign_conf_is_never_overwritten(self):
        (self.dir / "wg0.conf").write_text("[Interface]\n")
        self.assertIn("already exists", self.run_cmd(
            "init", "--endpoint", "vpn.example.org", rc=1))
        self.assertEqual(self.conf(), "[Interface]\n")
        self.assertFalse((self.dir / wgm.STATE_NAME).exists())

    def test_errors(self):
        self.assertIn("run 'init'", self.run_cmd("list", rc=1))
        self.assertIn("--endpoint", self.run_cmd("init", rc=1))
        self.init()
        self.assertIn("already exists", self.run_cmd("init", "--endpoint", "x", rc=1))
        self.run_cmd("create", "--name", "a")
        self.assertIn("already exists", self.run_cmd("create", "--name", "a", rc=1))
        self.assertIn("No client", self.run_cmd("remove", "--name", "b", rc=1))
        self.assertIn("single line", self.run_cmd("create", "--name", "a\n[Peer]", rc=1))

    def test_damaged_key_is_reported(self):
        self.init()
        self.run_cmd("create", "--name", "a")
        good = self.state()
        for owner, key in (("server", "private_key"), ("client", "private_key"),
                           ("client", "preshared_key")):
            state = json.loads(json.dumps(good))
            section = state["server"] if owner == "server" else state["clients"][0]
            section[key] = section[key].rstrip("=")
            (self.dir / wgm.STATE_NAME).write_text(json.dumps(state))
            error = self.run_cmd("create", "--name", "b", rc=1)
            self.assertIn(f"{key} of {'the server' if owner == 'server' else 'client'}", error)
            self.assertIn("'=' at the end", error)

    def test_endpoint(self):
        for given, expected in (("h.example", "h.example:1"), ("h.example:2", "h.example:2"),
                                ("192.0.2.1", "192.0.2.1:1"), ("2001:db8::1", "[2001:db8::1]:1"),
                                ("[2001:db8::1]:2", "[2001:db8::1]:2")):
            self.assertEqual(wgm.parse_endpoint(given, 1), expected)
        for bad in ("", "a b", "h:99999", "http://x"):
            with self.assertRaises(wgm.Error):
                wgm.parse_endpoint(bad, 1)

    def test_strip(self):
        self.init()
        state = self.state()
        state["server"]["extra"] = ["PostUp = sysctl -w a=b", "FwMark = 5"]
        stripped = wgm.strip_wg_quick(wgm.render_server(state))
        self.assertNotIn("Address", stripped)
        self.assertNotIn("PostUp", stripped)
        self.assertIn("FwMark = 5", stripped)
        self.assertIn("PrivateKey", stripped)


if __name__ == "__main__":
    unittest.main()
