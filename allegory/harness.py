#!/usr/bin/env python3
"""harness.py - local agentic loop with a local "sherpa" router.

Generic queries stay on the local model. Everything else goes to Venice,
and every remote byte travels through Tor (fail closed: no Tor, no request).
Each run is written to a local graph file (JSON + Mermaid). Stdlib only.

Money stays with the root: this program holds no wallet keys and has no code
that sends funds. It watches the Venice balance, enforces a session budget,
and tells you which wallet to top up from. Models and tools cannot reach any
of that.

  python3 harness.py --names        everything you can call by name
  python3 harness.py --check        preflight: Tor, Mullvad, key, local model
  python3 harness.py --models       list Venice model ids (through Tor)
  python3 harness.py "question"     one run   (no argument = REPL)

Prefix a query with @venice or @local to force a route.
Settings: optional config.json beside this file (same shape as DEFAULTS).
"""
import argparse
import ast
import datetime
import http.client
import ipaddress
import json
import operator
import os
import re
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import urllib.parse

DEFAULTS = {
    "tor": {"host": "127.0.0.1", "port": 9050},
    "providers": {
        # Any OpenAI-compatible endpoint can be added here. "via" is "tor" or "loopback".
        "local": {"base_url": "http://127.0.0.1:11434/v1", "model": "llama3.2", "via": "loopback"},
        "venice": {
            "base_url": "https://api.venice.ai/api/v1",
            "model": "zai-org-glm-5",
            "key_env": "VENICE_API_KEY",
            "via": "tor",
            "extra": {"venice_parameters": {"include_venice_system_prompt": False}},
        },
    },
    "router": {
        "sherpa": "local",      # provider that classifies and screens the query
        "generic": "local",     # where generic queries go
        "escalate": "venice",   # where everything else goes
        "rules": [              # checked before the sherpa verdict; first match wins
            {"match": r"(?i)\b(code|debug|refactor|prove|contract)\b", "to": "venice"},
        ],
    },
    # Wallets are funding sources that YOU operate. Nothing here can spend.
    "wallets": {
        "alcove": {"kind": "app", "how": "Alcove app on your phone (private USDCx on Aleo). Swap out or "
                   "withdraw to an asset Venice accepts, then add credit at venice.ai/settings/api."},
        "wagyu": {"kind": "keygen", "how": "wagyu CLI makes keys and addresses offline. It cannot show a "
                  "balance or send. Fund its address from another wallet, then add credit at "
                  "venice.ai/settings/api."},
        "manual": {"kind": "manual", "how": "Add credit at venice.ai/settings/api by any method."},
    },
    "wallet": {"active": "alcove", "low_balance_usd": 1.0, "session_budget_usd": 2.0},
    "tools": True,
    "max_steps": 6,
    "timeout": 120,
    "runs_dir": "runs",
    "require_mullvad": False,
    "assume_yes": False,
}

SHERPA_PROMPT = (
    "You are a router and a privacy screen. Reply on one line. "
    "First word: GENERIC if the request is small talk, a simple fact, a definition, a short "
    "rewrite, or anything a small local model answers well; otherwise ESCALATE (long reasoning, "
    "code, current information, expert depth). "
    "Then, only if the text contains personal identifiers (full name with address, phone, email, "
    "ID numbers), bank, card or wallet details, credentials, or asks to move money, add "
    "' WARN: ' and a reason of at most ten words."
)

COMMANDS = {
    "/names": "list everything callable by name",
    "/wallet NAME": "choose the wallet named in top-up hints",
    "/balance": "last Venice balance seen and session spend",
    "/check": "run the preflight",
    "/quit": "leave",
}


class ApiError(Exception):
    def __init__(self, status, text):
        super().__init__(f"HTTP {status}: {text[:300]}")
        self.status = status


class Stop(Exception):
    """A deliberate refusal (guard, budget, declined warning). Not a crash."""


# ---------------------------------------------------------------- transport

def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _recv(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("Tor SOCKS connection closed early")
        buf += chunk
    return buf


def socks5_connect(tor, host, port, iso, timeout):
    """Open a stream to host:port through Tor. The hostname is resolved by Tor,
    never locally. `iso` is sent as SOCKS credentials so each run gets its own circuit."""
    s = socket.create_connection((tor["host"], tor["port"]), timeout=timeout)
    try:
        s.sendall(b"\x05\x01\x02")
        if _recv(s, 2) != b"\x05\x02":
            raise ConnectionError("Tor SOCKS port refused username/password auth")
        cred = (iso or "harness").encode()
        s.sendall(b"\x01" + bytes([len(cred)]) + cred + bytes([len(cred)]) + cred)
        if _recv(s, 2)[1] != 0:
            raise ConnectionError("Tor SOCKS auth failed")
        name = host.encode("idna")
        s.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + struct.pack(">H", port))
        rep = _recv(s, 4)
        if rep[1] != 0:
            raise ConnectionError(f"Tor could not reach {host}:{port} (SOCKS error {rep[1]})")
        addr_len = {1: 4, 4: 16}.get(rep[3])
        if addr_len is None:
            addr_len = _recv(s, 1)[0]
        _recv(s, addr_len + 2)
        return s
    except Exception:
        s.close()
        raise


def http_json(cfg, prov, method, path, body=None, iso="", meta=None):
    """One request. Response headers are copied into `meta` (lower-case keys) if given."""
    u = urllib.parse.urlsplit(prov["base_url"].rstrip("/") + path)
    https = u.scheme == "https"
    host, port = u.hostname, u.port or (443 if https else 80)
    via = prov.get("via", "tor")
    timeout = cfg["timeout"]

    if via == "loopback":
        if not is_loopback(host):
            raise RuntimeError(f"{host} is not loopback; refusing a direct connection")
        cls = http.client.HTTPSConnection if https else http.client.HTTPConnection
        conn = cls(host, port, timeout=timeout)
    elif via == "tor":
        sock = socks5_connect(cfg["tor"], host, port, iso, timeout)
        if https:
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.sock = sock
    else:
        raise RuntimeError(f"unknown transport {via!r}")

    headers = {"Host": u.netloc, "Accept": "application/json", "User-Agent": "Mozilla/5.0"}
    key_env = prov.get("key_env")
    if key_env:
        key = os.environ.get(key_env)
        if not key and method == "POST":
            raise RuntimeError(f"set {key_env} first")
        if key:
            headers["Authorization"] = f"Bearer {key}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    try:
        conn.request(method, u.path, body=data, headers=headers)
        resp = conn.getresponse()
        text = resp.read(16 << 20).decode("utf-8", "replace")
        if meta is not None:
            meta.update({k.lower(): v for k, v in resp.getheaders()})
    finally:
        conn.close()
    if resp.status >= 400:
        raise ApiError(resp.status, text)
    return json.loads(text)


def chat(cfg, name, messages, tools=None, iso="", meta=None):
    prov = cfg["providers"][name]
    body = {"model": prov["model"], "messages": messages, **prov.get("extra", {})}
    if tools:
        body["tools"] = tools
    try:
        out = http_json(cfg, prov, "POST", "/chat/completions", body, iso, meta)
    except ApiError as e:
        if not (tools and e.status == 400):
            raise
        body.pop("tools")  # model without function calling: retry as plain chat
        out = http_json(cfg, prov, "POST", "/chat/completions", body, iso, meta)
    return out["choices"][0]["message"]


def is_remote(cfg, name):
    return cfg["providers"][name].get("via") != "loopback"


# -------------------------------------------------------------------- money

class Money:
    """Root-side view of the Venice balance. Read-only: there is no spend method."""

    def __init__(self, cfg):
        self.w = cfg["wallet"]
        self.wallets = cfg["wallets"]
        self.first = self.last = None

    def see(self, meta):
        try:
            total = sum(float(meta[h]) for h in ("x-venice-balance-usd", "x-venice-balance-diem") if h in meta)
        except (TypeError, ValueError):
            return
        if any(h in meta for h in ("x-venice-balance-usd", "x-venice-balance-diem")):
            self.last = total
            if self.first is None:
                self.first = total

    @property
    def spent(self):
        return 0.0 if self.first is None else max(0.0, self.first - self.last)

    def topup_hint(self):
        name = self.w["active"]
        return f"Top up from '{name}': {self.wallets[name]['how']}"

    def check_budget(self):
        if self.spent >= self.w["session_budget_usd"]:
            raise Stop(f"session budget reached (${self.spent:.2f} of ${self.w['session_budget_usd']:.2f}). "
                       "Raise wallet.session_budget_usd or restart to continue.")

    def low(self):
        if self.last is not None and self.last < self.w["low_balance_usd"]:
            return f"Venice balance is low (${self.last:.2f}). {self.topup_hint()}"

    def status(self):
        if self.last is None:
            return "no Venice balance seen yet (it arrives with the first Venice answer)"
        return (f"balance ${self.last:.2f} before the last request, session spend ${self.spent:.2f} "
                f"of ${self.w['session_budget_usd']:.2f}, wallet '{self.w['active']}'")


# -------------------------------------------------------------------- guard

def secret_findings(cfg, text):
    """Deterministic checks for things that must never leave the machine."""
    found = []
    for p in cfg["providers"].values():
        key = os.environ.get(p.get("key_env") or "")
        if key and key in text:
            found.append(f"your {p['key_env']} value")
    if re.search(r"APrivateKey1[0-9A-Za-z]{30,}", text):
        found.append("an Aleo private key")
    if re.search(r"AViewKey1[0-9A-Za-z]{30,}", text):
        found.append("an Aleo view key")
    if re.search(r"(?<![0-9A-Fa-f])(0x)?[0-9A-Fa-f]{64}(?![0-9A-Fa-f])", text):
        found.append("a 64-digit hex string (private-key shaped)")
    if re.search(r"(?<![A-Za-z])(?:[a-z]{3,8}\s+){11,}[a-z]{3,8}(?![A-Za-z])", text):
        found.append("12 or more plain lowercase words in a row (seed-phrase shaped)")
    return found


# -------------------------------------------------------------------- tools

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Mod: operator.mod, ast.Pow: operator.pow}


def calc(expression):
    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -ev(n.operand)
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Pow) and abs(b) > 1000:
                raise ValueError("exponent too large")
            return _OPS[type(n.op)](a, b)
        raise ValueError("only numbers and + - * / % ** are allowed")
    return str(ev(ast.parse(expression, mode="eval").body))


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


# Tools the model may call. Keep wallet and money functions OUT of this dict.
TOOLS = {"calc": calc, "now": now}
TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "calc", "description": "Evaluate an arithmetic expression.",
        "parameters": {"type": "object", "properties": {"expression": {"type": "string"}},
                       "required": ["expression"]}}},
    {"type": "function", "function": {
        "name": "now", "description": "Current local date and time.",
        "parameters": {"type": "object", "properties": {}}}},
]


# -------------------------------------------------------------------- graph

class Graph:
    """Linear trace of one run, kept on local disk only."""

    def __init__(self):
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        self.id = f"{stamp}-{secrets.token_hex(3)}"
        self.nodes, self.edges = [], []

    def add(self, kind, label, **data):
        nid = f"n{len(self.nodes)}"
        if self.nodes:
            self.edges.append([self.nodes[-1]["id"], nid])
        self.nodes.append({"id": nid, "kind": kind, "label": label, **data})
        return nid

    def save(self, runs_dir):
        os.makedirs(runs_dir, mode=0o700, exist_ok=True)
        base = os.path.join(runs_dir, self.id)
        with open(base + ".json", "w") as f:
            json.dump({"id": self.id, "nodes": self.nodes, "edges": self.edges}, f, indent=2)
        lines = ["flowchart TD"]
        for n in self.nodes:
            label = re.sub(r'["#\s]+', " ", f"{n['kind']}: {n['label']}")[:70]
            lines.append(f'  {n["id"]}["{label}"]')
        lines += [f"  {a} --> {b}" for a, b in self.edges]
        with open(base + ".mmd", "w") as f:
            f.write("\n".join(lines) + "\n")
        for ext in (".json", ".mmd"):
            os.chmod(base + ext, 0o600)
        return base


# ------------------------------------------------------------------- router

def route(cfg, query):
    """Return (provider, query, reason, warnings).
    Order: @prefix, rules, sherpa verdict. The sherpa also screens anything bound for a remote."""
    r = cfg["router"]
    target, why = None, None
    m = re.match(r"@(\w+)\s+(.+)", query, re.S)
    if m and m.group(1) in cfg["providers"]:
        target, query, why = m.group(1), m.group(2), "forced with @"
    else:
        for rule in r.get("rules", []):
            if re.search(rule["match"], query):
                target, why = rule["to"], f"rule {rule['match']}"
                break
    if target and not is_remote(cfg, target):
        return target, query, why, []

    warns = []
    try:
        msg = chat(cfg, r["sherpa"], [{"role": "system", "content": SHERPA_PROMPT},
                                      {"role": "user", "content": query}])
        verdict, _, warn = (msg.get("content") or "").partition("WARN:")
        if warn.strip():
            warns.append("sherpa: " + " ".join(warn.split())[:120])
        if target is None:
            generic = "GENERIC" in verdict.upper()
            target = r["generic"] if generic else r["escalate"]
            why = "sherpa: " + ("generic" if generic else "escalate")
    except Exception as e:
        if target is None:
            target, why = r["escalate"], f"sherpa unavailable ({type(e).__name__}), escalated"
        if is_remote(cfg, target):
            warns.append("the sherpa is unavailable, so this query was not screened")
    return target, query, why, (warns if is_remote(cfg, target) else [])


# --------------------------------------------------------------------- loop

def mullvad_connected():
    """True/False from the Mullvad CLI, or None when the CLI is not installed."""
    exe = shutil.which("mullvad")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "status"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return False
    return out.strip().lower().startswith("connected")


def default_ask(cfg, name, warns):
    for w in warns:
        print(f"warning: {w}", file=sys.stderr)
    if cfg["assume_yes"]:
        return True
    if not sys.stdin.isatty():
        raise Stop("a warning needs your confirmation; rerun with --yes to accept it")
    return input(f"send to {name} anyway? [y/N] ").strip().lower() in ("y", "yes")


def run(cfg, query, money=None, ask=None):
    money = money or Money(cfg)
    ask = ask or (lambda name, warns: default_ask(cfg, name, warns))
    g = Graph()
    g.add("query", query)
    name, q, why, warns = route(cfg, query)
    g.add("route", f"{name} ({why})")
    prov = cfg["providers"][name]
    remote = is_remote(cfg, name)

    if remote:
        secrets_found = secret_findings(cfg, q)
        if secrets_found:
            g.add("blocked", "; ".join(secrets_found))
            g.save(cfg["runs_dir"])
            raise Stop(f"not sent to {name}: the text contains " + "; ".join(secrets_found) +
                       ". Remove it, or use @local to keep the query on this machine.")
        if cfg["require_mullvad"] and mullvad_connected() is not True:
            raise Stop("Mullvad is not connected and require_mullvad is on")
        low = money.low()
        if low:
            warns.append(low)
        if warns:
            for w in warns:
                g.add("warn", w)
            if not ask(name, warns):
                g.save(cfg["runs_dir"])
                raise Stop("not sent")

    iso = secrets.token_hex(8)  # one Tor circuit per run
    tools = TOOL_SPECS if cfg["tools"] else None
    messages = [{"role": "user", "content": q}]
    answer = "(stopped: step limit reached)"
    for _ in range(cfg["max_steps"]):
        meta = {}
        if remote:
            money.check_budget()
        try:
            msg = chat(cfg, name, messages, tools, iso, meta)
        except ApiError as e:
            if e.status == 402:
                raise Stop(f"{name} says payment is required. {money.topup_hint()}") from None
            raise
        if remote:
            money.see(meta)
        calls = msg.get("tool_calls") or []
        g.add("model", f"{name}/{prov['model']}", content=msg.get("content"))
        if not calls:
            answer = msg.get("content") or ""
            break
        messages.append({"role": "assistant", "content": msg.get("content"), "tool_calls": calls})
        for c in calls:
            fn = c["function"]["name"]
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
                out = TOOLS[fn](**args)
            except Exception as e:
                args, out = c["function"].get("arguments"), f"error: {e}"
            g.add("tool", f"{fn} -> {out}", args=args)
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": str(out)})
    g.add("answer", answer)
    return answer, name, why, g.save(cfg["runs_dir"])


# ---------------------------------------------------------------------- cli

def merge(base, over):
    out = dict(base)
    for k, v in over.items():
        out[k] = merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def load_config(path):
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    if os.path.exists(path):
        with open(path) as f:
            return merge(DEFAULTS, json.load(f))
    return merge(DEFAULTS, {})


def set_wallet(cfg, name):
    if name not in cfg["wallets"]:
        raise Stop(f"no wallet named {name!r}. Known: {', '.join(cfg['wallets'])}")
    cfg["wallet"] = dict(cfg["wallet"], active=name)


def names(cfg):
    out = ["providers (prefix a query):"]
    for n, p in cfg["providers"].items():
        out.append(f"  @{n:8} {p['model']}, {'through Tor' if is_remote(cfg, n) else 'on this machine'}")
    out.append("wallets (--wallet NAME or /wallet NAME):")
    for n, w in cfg["wallets"].items():
        star = "*" if n == cfg["wallet"]["active"] else " "
        out.append(f" {star}{n:8} [{w['kind']}] {w['how']}")
    out.append("commands (in the REPL):")
    out += [f"  {c:13} {d}" for c, d in COMMANDS.items()]
    out.append("tools the model may call: " + ", ".join(TOOLS))
    return "\n".join(out)


def check(cfg):
    ok = True
    try:
        socket.create_connection((cfg["tor"]["host"], cfg["tor"]["port"]), timeout=5).close()
        print(f"tor      ok   {cfg['tor']['host']}:{cfg['tor']['port']}")
    except OSError as e:
        ok = False
        print(f"tor      FAIL {e}  (start Tor; remote calls are blocked until then)")
    mv = mullvad_connected()
    print("mullvad  " + {True: "ok   connected", False: "WARN not connected",
                         None: "skip CLI not found, not checked"}[mv])
    for name, p in cfg["providers"].items():
        if p.get("key_env"):
            have = bool(os.environ.get(p["key_env"]))
            ok = ok and have
            print(f"{name:8} " + (f"ok   {p['key_env']} set" if have else f"FAIL {p['key_env']} not set"))
    try:
        http_json(cfg, cfg["providers"][cfg["router"]["sherpa"]], "GET", "/models")
        print("sherpa   ok   local model endpoint answers")
    except Exception as e:
        print(f"sherpa   WARN {e}  (queries escalate unscreened, with a warning)")
    print(f"wallet   info '{cfg['wallet']['active']}', budget ${cfg['wallet']['session_budget_usd']:.2f} per session")
    return ok


def main():
    ap = argparse.ArgumentParser(description="Local agentic loop: sherpa router, Venice over Tor.")
    ap.add_argument("query", nargs="*")
    ap.add_argument("--config")
    ap.add_argument("--wallet", help="wallet named in top-up hints (see --names)")
    ap.add_argument("--yes", action="store_true", help="accept sherpa warnings without asking")
    ap.add_argument("--names", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--models", action="store_true")
    a = ap.parse_args()
    cfg = load_config(a.config)
    cfg["assume_yes"] = cfg["assume_yes"] or a.yes
    try:
        if a.wallet:
            set_wallet(cfg, a.wallet)
    except Stop as e:
        sys.exit(str(e))

    if a.names:
        print(names(cfg))
        return
    if a.check:
        sys.exit(0 if check(cfg) else 1)
    if a.models:
        data = http_json(cfg, cfg["providers"]["venice"], "GET", "/models", iso=secrets.token_hex(8))
        print("\n".join(m["id"] for m in data.get("data", [])))
        return

    money = Money(cfg)

    def one(q):
        try:
            answer, name, why, path = run(cfg, q, money)
            print(f"{answer}\n\n[{name}: {why}] [graph: {path}.mmd]")
        except Stop as e:
            print(f"stopped: {e}", file=sys.stderr)
            return 2
        except Exception as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        return 0

    if a.query:
        sys.exit(one(" ".join(a.query)))
    while True:
        try:
            q = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if q in ("/quit", "/exit"):
            break
        if q == "/names":
            print(names(cfg))
        elif q == "/balance":
            print(money.status())
        elif q == "/check":
            check(cfg)
        elif q.startswith("/wallet"):
            try:
                set_wallet(cfg, q[7:].strip())
                money.w = cfg["wallet"]
                print(money.topup_hint())
            except Stop as e:
                print(e)
        elif q.startswith("/"):
            print("unknown command; try /names")
        elif q:
            one(q)


if __name__ == "__main__":
    main()
