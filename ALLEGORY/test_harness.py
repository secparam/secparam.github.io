"""End-to-end test: fake SOCKS5 proxy (stands in for Tor) + mock OpenAI-style servers.
Run:  python3 test_harness.py [dir containing harness.py]"""
import json, os, socket, struct, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__)))
import harness

seen = {"socks": [], "venice_bodies": [], "local_bodies": []}
state = {"balance": 5.0}


def make_server(kind):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _send(self, code, obj, bal=False):
            b = json.dumps(obj).encode()
            self.send_response(code); self.send_header("Content-Length", str(len(b)))
            if bal:
                self.send_header("x-venice-balance-usd", str(state["balance"]))
                self.send_header("x-venice-balance-diem", "0")
                state["balance"] -= 0.5
            self.end_headers(); self.wfile.write(b)
        def do_GET(self):
            self._send(200, {"data": [{"id": "m1"}, {"id": "m2"}]})
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen[kind + "_bodies"].append((dict(self.headers), body))
            msgs = body["messages"]
            say = lambda t: {"choices": [{"message": {"role": "assistant", "content": t}}]}
            if kind == "local":
                if msgs[0]["role"] == "system":
                    q = msgs[-1]["content"]
                    word = "GENERIC" if "hello" in q else "ESCALATE"
                    if "my address" in q: word += " WARN: contains a home address"
                    return self._send(200, say(word))
                return self._send(200, say("hi from local"))
            if "broke" in msgs[0]["content"]:
                return self._send(402, {"error": "payment required"})
            if "notools" in msgs[0]["content"] and "tools" in body:
                return self._send(400, {"error": "tools unsupported"})
            if "tools" in body and msgs[-1]["role"] != "tool":
                return self._send(200, {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "calc", "arguments": '{"expression": "6*7"}'}}]}}]}, bal=True)
            return self._send(200, say(f"venice says {msgs[-1]['content']}"), bal=True)
    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s.server_address[1]


def fake_tor(target_port):
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen()
    def pipe(a, b):
        try:
            while (d := a.recv(65536)): b.sendall(d)
        except OSError: pass
        finally:
            try: b.shutdown(socket.SHUT_WR)
            except OSError: pass
    def handle(c):
        r = harness._recv
        try:
            assert r(c, 3) == b"\x05\x01\x02"
        except ConnectionError:
            return c.close()  # bare port probe from check()
        c.sendall(b"\x05\x02")
        _, ul = r(c, 2); user = r(c, ul); pl = r(c, 1)[0]; r(c, pl); c.sendall(b"\x01\x00")
        hdr = r(c, 4); assert hdr[3] == 3, "must send a hostname, not an IP"
        host = r(c, r(c, 1)[0]).decode(); port = struct.unpack(">H", r(c, 2))[0]
        seen["socks"].append((host, port, user.decode()))
        up = socket.create_connection(("127.0.0.1", target_port))
        c.sendall(b"\x05\x00\x00\x01" + b"\0" * 6)
        threading.Thread(target=pipe, args=(c, up), daemon=True).start()
        pipe(up, c)
    def loop():
        while True:
            c, _ = srv.accept(); threading.Thread(target=handle, args=(c,), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    return srv.getsockname()[1]


def stopped(fn, needle):
    try: fn()
    except harness.Stop as e:
        assert needle in str(e), str(e); return
    raise SystemExit(f"expected Stop containing {needle!r}")


vport, lport = make_server("venice"), make_server("local")
tport = fake_tor(vport)
os.environ["VENICE_API_KEY"] = "test-key-123456"
runs = tempfile.mkdtemp()
cfg = harness.merge(harness.DEFAULTS, {
    "tor": {"port": tport}, "runs_dir": runs, "timeout": 10,
    "wallet": {"session_budget_usd": 100},
    "providers": {"local": {"base_url": f"http://127.0.0.1:{lport}/v1"},
                  "venice": {"base_url": "http://venice.test:8080/v1"}}})
never = lambda name, warns: (_ for _ in ()).throw(SystemExit(f"unexpected warning {warns}"))

# 1 generic -> local, no SOCKS use
ans, name, why, path = harness.run(cfg, "hello there", ask=never)
assert (ans, name) == ("hi from local", "local"), (ans, name, why)
assert seen["socks"] == []

# 2 escalate -> venice via SOCKS with hostname, tool loop runs, balance tracked
money = harness.Money(cfg)
ans, name, why, path = harness.run(cfg, "what is six times seven, think hard", money, never)
assert name == "venice" and ans == "venice says 42", (ans, name, why)
assert seen["socks"][0][:2] == ("venice.test", 8080)
hdrs, body = seen["venice_bodies"][0]
assert hdrs["Authorization"] == "Bearer test-key-123456" and hdrs["Host"] == "venice.test:8080"
assert body["venice_parameters"] == {"include_venice_system_prompt": False}
g = json.load(open(path + ".json"))
assert [n["kind"] for n in g["nodes"]] == ["query", "route", "model", "tool", "model", "answer"]
assert "test-key" not in open(path + ".json").read()
assert open(path + ".mmd").read().startswith("flowchart TD")
assert oct(os.stat(path + ".json").st_mode)[-3:] == "600"
assert (money.first, money.last, money.spent) == (5.0, 4.5, 0.5), (money.first, money.last)
iso1 = seen["socks"][0][2]

# 3 rule + @prefix + per-run isolation
_, name, why, _ = harness.run(cfg, "debug this", ask=never)
assert name == "venice" and why.startswith("rule")
assert seen["socks"][-1][2] != iso1
n_local = len(seen["local_bodies"])
_, name, why, _ = harness.run(cfg, "@local hello", ask=never)
assert name == "local" and why == "forced with @"
assert len(seen["local_bodies"]) == n_local + 1, "forced local must skip the sherpa call"

# 4 model without tools: 400 then retry
ans, name, _, _ = harness.run(cfg, "@venice notools please", ask=never)
assert ans == "venice says notools please", ans

# 5 fail closed: Tor down -> error, nothing direct
dead = harness.merge(cfg, {"tor": {"port": 1}})
try: harness.run(dead, "@venice x", ask=never); raise SystemExit("should have failed")
except OSError: pass
bad = harness.merge(cfg, {"providers": {"venice": {"via": "loopback", "base_url": "https://api.venice.ai/api/v1"}}})
try: harness.run(bad, "@venice x", ask=never); raise SystemExit("should have refused")
except RuntimeError as e: assert "not loopback" in str(e)

# 6 sherpa warnings: asked once, decline stops, accept sends; unattended refuses
asked = []
n_v = len(seen["venice_bodies"])
stopped(lambda: harness.run(cfg, "plan a trip from my address 1 Main St", ask=lambda n, w: asked.append(w) or False), "not sent")
assert len(seen["venice_bodies"]) == n_v and "home address" in asked[0][0]
ans, name, _, path = harness.run(cfg, "plan a trip from my address 1 Main St", ask=lambda n, w: True)
assert name == "venice" and "warn" in [n["kind"] for n in json.load(open(path + ".json"))["nodes"]]
stopped(lambda: harness.run(cfg, "@venice explain my address format"), "rerun with --yes")  # stdin is not a tty here
yes = harness.merge(cfg, {"assume_yes": True})
assert harness.run(yes, "@venice explain my address format")[1] == "venice"
# sherpa down: escalates, but only with an "unscreened" warning
nolocal = harness.merge(cfg, {"providers": {"local": {"base_url": "http://127.0.0.1:1/v1"}}})
asked.clear()
_, name, why, _ = harness.run(nolocal, "hello there", ask=lambda n, w: asked.append(w) or True)
assert name == "venice" and "unavailable" in why and "not screened" in asked[0][0]

# 7 secrets never leave: blocked for remote, allowed for local, no override
n_v = len(seen["venice_bodies"])
for secret, label in [("APrivateKey1" + "z" * 47, "Aleo private key"), ("AViewKey1" + "q" * 44, "view key"),
                      ("0x" + "ab" * 32, "hex"), ("test-key-123456", "VENICE_API_KEY"),
                      ("abandon ability able about above absent absorb abstract absurd abuse access accident", "seed")]:
    stopped(lambda: harness.run(yes, f"@venice check this {secret} ok", ask=lambda n, w: True), label)
assert len(seen["venice_bodies"]) == n_v
assert harness.run(cfg, "@local store APrivateKey1" + "z" * 47, ask=never)[1] == "local"
assert harness.secret_findings(cfg, "I want to know how to sort a list in python and why it is slow") == []
assert harness.secret_findings(cfg, "commit 3f2a9c1 and sha256 of the empty string") == []

# 8 money: 402 names the wallet, low balance warns, budget stops, no spend path exists
stopped(lambda: harness.run(cfg, "@venice broke", ask=never), "Top up from 'alcove'")
w2 = harness.merge(cfg, {}); harness.set_wallet(w2, "wagyu")
stopped(lambda: harness.run(w2, "@venice broke", ask=never), "Top up from 'wagyu'")
stopped(lambda: harness.set_wallet(w2, "nope"), "no wallet named")
m = harness.Money(harness.merge(cfg, {"wallet": {"low_balance_usd": 10}}))
harness.run(cfg, "@venice hi there", m, never)
asked.clear()
harness.run(cfg, "@venice hi again", m, lambda n, w: asked.append(w) or True)
assert "balance is low" in asked[0][0] and "alcove" in asked[0][0]
state["balance"] = 50.0
tight = harness.merge(cfg, {"wallet": {"session_budget_usd": 0.4}})
m = harness.Money(tight)
harness.run(tight, "@venice one", m, never)  # two calls (tool loop): spend reaches 0.50
stopped(lambda: harness.run(tight, "@venice two", m, never), "session budget reached")
assert not [a for a in dir(harness.Money) if any(v in a for v in ("pay", "send", "spend", "transfer"))]
assert set(harness.TOOLS) == {"calc", "now"}

# 9 tools, names, models listing, check
assert harness.calc("2**10 + 1") == "1025"
try: harness.calc("__import__('os')"); raise SystemExit("unsafe")
except ValueError: pass
out = harness.names(cfg)
assert all(s in out for s in ("@venice", "@local", "*alcove", "wagyu", "manual", "/wallet NAME", "calc"))
assert harness.http_json(cfg, cfg["providers"]["venice"], "GET", "/models")["data"][0]["id"] == "m1"
assert harness.check(cfg) is True
assert harness.DEFAULTS["wallet"]["active"] == "alcove" and "assume_yes" in harness.DEFAULTS
print("ALL PASS")
