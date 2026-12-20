#!/usr/bin/env python3
"""pay.py - render a Zcash (ZIP-321) payment-request QR to fund harness usage.

You supply YOUR OWN destination address: your wallet, or a swap/bridge deposit
address that converts ZEC into what Venice actually accepts. This tool never
ships or invents an address - without one it refuses to run, so funds cannot be
misdirected to anything baked in. It draws a QR and nothing else: it does not
move money, hold a key, or confirm that a payment arrived.

Reality check: Venice bills USDC via x402, or card/DIEM - there is no direct ZEC
rail. Shielded ZEC funds Venice only if the address below is your own wallet or a
swap whose USDC output you then x402-top-up. A single scan does not reach Venice.

  pay.py --address <zaddr> --usd 100 --price 35.0     # amount embedded in the request
  pay.py --address <zaddr> --zec 2.85
  pay.py --address <zaddr> --usd 100                  # try to fetch a live ZEC price
  pay.py --address <zaddr>                            # address-only: you pick the amount in-wallet
  pay.py --address <zaddr> --zec 2.85 --svg pay.svg   # also write an SVG for the boot screen

Needs:  pip install segno --break-system-packages
"""
import argparse
import sys
import urllib.parse
import urllib.request

try:
    import segno
except ImportError:
    sys.exit("pay.py needs the 'segno' package: pip install segno --break-system-packages")


def fetch_price():
    """Best-effort ZEC/USD. Returns float or None. Direct HTTPS (not via Tor)."""
    url = "https://api.coingecko.com/api/v3/simple/price?ids=zcash&vs_currencies=usd"
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            import json
            return float(json.load(r)["zcash"]["usd"])
    except Exception:
        return None


def fmt_zec(amount):
    """ZEC has 8 decimals. Trim trailing zeros but keep a valid decimal."""
    s = f"{amount:.8f}".rstrip("0").rstrip(".")
    return s or "0"


def build_uri(address, zec=None, memo=None):
    """ZIP-321 payment request. Address-only if zec is None."""
    params = []
    if zec is not None:
        params.append(("amount", fmt_zec(zec)))
    if memo:
        import base64
        params.append(("memo", base64.urlsafe_b64encode(memo.encode()).decode().rstrip("=")))
    q = "&".join(f"{k}={urllib.parse.quote(v, safe='')}" for k, v in params)
    return f"zcash:{address}" + (f"?{q}" if q else "")


def main():
    ap = argparse.ArgumentParser(description="Render a Zcash payment-request QR.")
    ap.add_argument("--address", required=True, help="YOUR destination z-address / unified address")
    ap.add_argument("--usd", type=float, help="amount in USD (converted with --price or a live quote)")
    ap.add_argument("--zec", type=float, help="amount in ZEC (overrides --usd)")
    ap.add_argument("--price", type=float, help="ZEC/USD price to use with --usd (skips the live fetch)")
    ap.add_argument("--memo", help="optional shielded memo text")
    ap.add_argument("--svg", help="also write the QR to this SVG file")
    a = ap.parse_args()

    if not a.address.lower().startswith(("u1", "zs", "ztestsapling", "utest")):
        print("warning: that does not look like a shielded/unified Zcash address; "
              "double-check before sending.", file=sys.stderr)

    zec = a.zec
    if zec is None and a.usd is not None:
        price = a.price or fetch_price()
        if not price:
            sys.exit("could not get a ZEC price; pass --price or --zec.")
        zec = a.usd / price
        print(f"~${a.usd:.2f} at ${price:.2f}/ZEC  ->  {fmt_zec(zec)} ZEC")

    uri = build_uri(a.address, zec, a.memo)
    print(f"\npayment request:\n  {uri}\n")

    qr = segno.make(uri, error="m")          # ~15% error correction
    qr.terminal(compact=True)                # draw in the terminal
    if a.svg:
        qr.save(a.svg, scale=6, dark="#39ff8a", light="#02070a", border=2)
        print(f"\nwrote {a.svg}")
    print("\nScan with your Zcash wallet, confirm the address and amount yourself, and send.")
    print("This tool sent nothing and cannot see whether a payment arrived.")


if __name__ == "__main__":
    main()
