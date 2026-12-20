# Harness: engineering spec (meta version)

Status: v0. Venice is the only remote provider built. Everything else is a named slot.

## Concept

A local agentic loop. A small local model (the "sherpa") reads each query and decides where it runs: generic queries stay on the local model, the rest go to a paid remote model. All remote traffic leaves through Tor. Every run is traced to a local graph file. After the first working setup (bootstrap), each part is swappable by config.

## Flow

```mermaid
flowchart TD
  Q[query] --> R{router}
  R -->|"@prefix"| P[provider]
  R -->|rule match| P
  R -->|sherpa: generic| L[local model, loopback]
  R -->|sherpa: escalate| P
  P -->|Tor SOCKS5, one circuit per run| V[Venice API]
  L --> LOOP[tool loop, max_steps]
  V --> LOOP
  LOOP --> A[answer]
  A --> G[runs/ID.json + .mmd, local disk]
```

## Components

| Part | v0 | Interface to keep stable |
| --- | --- | --- |
| Router | `@name` prefix, then regex rules, then sherpa verdict (GENERIC / ESCALATE) | `route(cfg, query) -> (provider, query, reason)` |
| Sherpa | Any local OpenAI-compatible server (Ollama default, port 11434) | one-word classification call |
| Providers | `local`, `venice` | config entry: `base_url`, `model`, `key_env`, `via`, `extra` |
| Transport | `loopback` (direct, loopback hosts only) and `tor` (SOCKS5, DNS resolved by Tor) | `http_json(cfg, prov, method, path, body, iso)` |
| Loop | OpenAI-style tool calls, `calc` and `now`, step cap | `TOOLS` dict + `TOOL_SPECS` list |
| Graph | Linear trace per run, JSON + Mermaid, files mode 600 | `Graph.add(kind, label, **data)` |
| Preflight | `--check`: Tor port, Mullvad CLI, API key, local endpoint | exit code 0 / 1 |

## Network rules (invariants)

1. A provider marked `tor` never connects directly. Tor down means the call fails.
2. A provider marked `loopback` is refused unless the host is loopback.
3. Hostnames go to Tor unresolved, so there are no local DNS lookups for remote hosts.
4. Each run uses fresh SOCKS credentials, which gives it its own Tor circuit.
5. No telemetry. The only files written are under `runs/`.

## Phases

**Bootstrap (fixed defaults):** Mullvad on as the system VPN, Tor running locally on 9050 (Tor travels inside Mullvad), Brave as the browser for the Venice dashboard and wallet, Venice as the single remote. `require_mullvad: true` makes remote calls refuse to run when the Mullvad CLI does not report "Connected".

**Modular (after bootstrap):** swap by editing `config.json` only.

- Add an OpenAI-compatible provider: one config entry, then point a rule or `router.escalate` at it.
- Change the sherpa: set `router.sherpa` to any provider name.
- Add routing: append `{"match": regex, "to": provider}` rules.
- Add a tool: one function in `TOOLS`, one schema in `TOOL_SPECS`.

## Money (root only)

The root holds the money. In code that means:

- No wallet keys are read, stored or generated. There is no function that sends funds.
- `Money` is read-only. It reads `x-venice-balance-usd` and `x-venice-balance-diem` from Venice answers, tracks session spend, and stops the loop at `wallet.session_budget_usd`.
- Nothing in `TOOLS` touches money, so a model (or text injected into a model) cannot spend or see wallet data.
- HTTP 402 from Venice stops the run and names the active wallet with its top-up steps.

Wallets are named funding sources that the person operates by hand:

| Name | Kind | What it is |
| --- | --- | --- |
| `alcove` (default) | app | Aleo Labs' phone wallet for private USDCx. No CLI or API the harness can drive. |
| `wagyu` | keygen | Offline key and address generator. Cannot show a balance or send. |
| `manual` | manual | Any other route to Venice credit. |

Select with `--wallet NAME` or `/wallet NAME`. Add one with a `wallets` entry in `config.json`.

## Sherpa warnings and the secret guard

Applied to anything bound for a remote provider, whatever chose the route.

1. **Secret guard (hard stop, no override):** the query is refused if it contains a configured API key value, an Aleo private key or view key, a 64-digit hex string, or 12+ plain lowercase words in a row. `@local` still works.
2. **Sherpa screen (needs a yes):** the sherpa adds `WARN: reason` when it sees personal identifiers, bank, card or wallet details, credentials, or a request to move money.
3. **Unscreened (needs a yes):** if the sherpa is down, the query can still escalate, but only after a warning.
4. **Low balance (needs a yes):** below `wallet.low_balance_usd`.

A yes comes from the terminal prompt or `--yes`. With no terminal and no `--yes`, the run stops.

## Review (v0.1)

Fixed in this pass:

- Sherpa failure used to send queries to Venice silently. It now warns first.
- Rule and `@venice` routes used to skip the sherpa. They are now screened too.
- Response bodies are capped at 16 MB.
- Refusals exit with code 2, errors with 1.

Open:

- Balance headers report the amount before each request, so the budget can overshoot by one call.
- The sherpa screen is a small model's opinion. It will miss things and flag harmless ones. The secret guard is pattern-based and can be evaded by reformatting.
- wagyu's last release is 0.6.3 and it predates Aleo mainnet. Check its maintenance state before trusting keys from it with real funds.
- Swap-out from Alcove to an asset Venice accepts is not automated and the exact route was not verified.

## Slots not built

- **Claude:** needs an adapter, since Anthropic's Messages format differs from OpenAI's. Same transport, same loop.
- **"neon", "astra":** names not confirmed. Config slots only once the endpoints are known.
- **Automated payment (x402):** would need a signing key inside the harness, which breaks "root holds the money". Left out on purpose.
- **Image generation:** the loop is text only.

## Known limits

- Venice sees prompt content. Tor hides the IP, not the text.
- One API key links all runs to one account, whatever the circuit.
- Venice funding is USDC or DIEM on Base or Solana. Those chains are public, so funding is traceable unless the wallet itself is unlinked from you.
- Venice may challenge or block Tor exit IPs. Not tested against the live API.
- The graph files hold full prompts and answers in plain text.
- Default Venice model id may go stale. `--models` lists live ids.

## Test coverage

`test_harness.py` runs the whole path against a fake SOCKS5 proxy and mock model servers: local routing, escalation, rules, `@` override, tool loop, retry without tools, per-run isolation, fail-closed on Tor down, refusal of non-loopback direct calls, graph output.
