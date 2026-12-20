#!/usr/bin/env python3
"""pay.py - render a Zcash (ZIP-321) payment-request QR to fund harness usage.

Units are ZEC-native. ZEC is the amount you actually send and is authoritative;
USD is shown only as an approximation with an FX band, because by the time a swap
settles the dollar value has moved.

You supply YOUR OWN destination address: your wallet, or a swap/bridge deposit
address that converts ZEC into what Venice accepts (Venice has no direct ZEC
rail). This tool never ships or invents an address - without one it refuses to
run. It draws a QR and nothing else: it moves no money, holds no key, and cannot
see whether a payment arrived.

Privacy: the only thing that touches the network is the optional ZEC/USD price
lookup, and it goes over Tor. If Tor is down, pay.py will NOT quietly fall back to
a clearnet lookup - it warns that your IP and the fact you priced ZEC would be
exposed, and makes you type an unambiguous phrase to do it anyway. Pass --price or
--zec to price it with no network call at all (zero exposure).

  pay.py --address <zaddr> --zec 2.85
  pay.py --address <zaddr> --usd 100 --price 35       # no network
  pay.py --address <zaddr> --usd 100                  # price over Tor
  pay.py --address <zaddr> --zec 2.85 --band 5        # +/-5% FX band (default 3)
  pay.py --address <zaddr> --zec 2.85 --svg pay.svg

Needs:  pip install segno --break-system-packages
"""
import argparse
import http.client
import socket
import ssl
import struct
import sys
import urllib.parse

try:
    import segno
except ImportError:
    sys.exit("pay.py needs the 'segno' package: pip install segno --break-system-packages")

PRICE_HOST = "api.coingecko.com"
PRICE_PATH = "/api/v3/simple/price?ids=zcash&vs_currencies=usd"
EXPOSE_PHRASE = "EXPOSE MY IP"


class TorUnavailable(Exception):
    pass


def _recvn(s, n):
    b = b""
    while len(b) < n:
        c = s.recv(n - len(b))
        if not c:
            raise TorUnavailable("Tor SOCKS closed early")
        b += c
    return b


def _tor_socket(host, port, tor=("127.0.0.1", 9050), timeout=15):
    """Open a stream to host:port through Tor (SOCKS5, host resolved by Tor)."""
    try:
        s = socket.create_connection(tor, timeout)
    except OSError as e:
        raise TorUnavailable(f"no Tor SOCKS at {tor[0]}:{tor[1]} ({e})")
    try:
        s.sendall(b"\x05\x01\x00")                      # SOCKS5, no-auth
        if _recvn(s, 2) != b"\x05\x00":
            raise TorUnavailable("Tor refused the SOCKS handshake")
        h = host.encode("idna")
        s.sendall(b"\x05\x01\x00\x03" + bytes([len(h)]) + h + struct.pack(">H", port))
        rep = _recvn(s, 4)
        if rep[1] != 0:
            raise TorUnavailable(f"Tor could not reach {host} (SOCKS error {rep[1]})")
        alen = {1: 4, 4: 16}.get(rep[3]) or _recvn(s, 1)[0]
        _recvn(s, alen + 2)
        return s
    except TorUnavailable:
        s.close()
        raise


def _parse_price(body):
    import json
    return float(json.loads(body)["zcash"]["usd"])


def price_over_tor():
    sock = _tor_socket(PRICE_HOST, 443)
    sock = ssl.create_default_context().wrap_socket(sock, server_hostname=PRICE_HOST)
    conn = http.client.HTTPConnection(PRICE_HOST, 443, timeout=15)
    conn.sock = sock
    try:
        conn.request("GET", PRICE_PATH, headers={"Host": PRICE_HOST, "User-Agent": "curl/8"})
        return _parse_price(conn.getresponse().read())
    finally:
        conn.close()


def price_over_clearnet():
    conn = http.client.HTTPSConnection(PRICE_HOST, timeout=15)
    try:
        conn.request("GET", PRICE_PATH, headers={"User-Agent": "curl/8"})
        return _parse_price(conn.getresponse().read())
    finally:
        conn.close()


def get_price():
    """ZEC/USD over Tor. If Tor is down, warn hard and require the phrase for clearnet."""
    try:
        return price_over_tor(), "tor"
    except TorUnavailable as e:
        sys.stderr.write(
            "\n" + "!" * 60 +
            f"\n!! PRIVACY WARNING: Tor is not available ({e}).\n"
            "!! A clearnet price lookup would EXPOSE YOUR IP ADDRESS and reveal\n"
            "!! that you are pricing ZEC. Metadata leak is possible.\n"
            "!! Safer: cancel and re-run with --price or --zec (no network at all).\n" +
            "!" * 60 + "\n")
        if not sys.stdin.isatty():
            raise TorUnavailable("Tor down and no terminal to confirm; refusing clearnet. "
                                 "Use --price or --zec.") from None
        ans = input(f'To price it over clearnet anyway, type exactly  {EXPOSE_PHRASE}  : ')
        if ans.strip() != EXPOSE_PHRASE:
            sys.exit("aborted; nothing exposed. Use --price or --zec to avoid the network.")
        return price_over_clearnet(), "clearnet"


def fmt_zec(amount):
    s = f"{amount:.8f}".rstrip("0").rstrip(".")
    return s or "0"


def build_uri(address, zec=None, memo=None):
    params = []
    if zec is not None:
        params.append(("amount", fmt_zec(zec)))
    if memo:
        import base64
        params.append(("memo", base64.urlsafe_b64encode(memo.encode()).decode().rstrip("=")))
    q = "&".join(f"{k}={urllib.parse.quote(v, safe='')}" for k, v in params)
    return f"zcash:{address}" + (f"?{q}" if q else "")


def main():
    ap = argparse.ArgumentParser(description="Render a Zcash payment-request QR (ZEC-native).")
    ap.add_argument("--address", required=True, help="YOUR destination z-address / unified address")
    ap.add_argument("--usd", type=float, help="target USD (converted to ZEC via --price or Tor quote)")
    ap.add_argument("--zec", type=float, help="amount in ZEC (authoritative; overrides --usd)")
    ap.add_argument("--price", type=float, help="ZEC/USD to use (no network call)")
    ap.add_argument("--band", type=float, default=3.0, help="FX band percent for the USD estimate (default 3)")
    ap.add_argument("--memo", help="optional shielded memo text")
    ap.add_argument("--svg", help="also write the QR to this SVG file")
    a = ap.parse_args()

    if not a.address.lower().startswith(("u1", "zs", "ztestsapling", "utest")):
        print("warning: that does not look like a shielded/unified Zcash address; "
              "double-check before sending.", file=sys.stderr)

    # Resolve the authoritative ZEC amount and a price for the USD estimate.
    price, path = (a.price, "given") if a.price else (None, None)
    zec = a.zec
    if zec is None:
        if a.usd is None:
            zec = None  # address-only request; wallet will prompt for the amount
        else:
            if price is None:
                price, path = get_price()
            zec = a.usd / price

    # Display: ZEC first (native), USD approximate with an FX band.
    if zec is not None:
        line = f"{fmt_zec(zec)} ZEC"
        if price:
            mid = zec * price
            delta = mid * a.band / 100.0
            src = {"tor": "via Tor", "clearnet": "CLEARNET", "given": "fixed price"}.get(path, "")
            line += f"  (~${mid:,.2f} \u00b1 ${delta:,.2f} USD, at ${price:,.2f}/ZEC \u00b1{a.band:g}%, {src})"
        print("\n" + line + "\n")
    else:
        print("\naddress-only request: your wallet will ask for the amount.\n")

    uri = build_uri(a.address, zec, a.memo)
    print(f"payment request:\n  {uri}\n")
    qr = segno.make(uri, error="m")
    qr.terminal(compact=True)
    if a.svg:
        qr.save(a.svg, scale=6, dark="#39ff8a", light="#02070a", border=2)
        print(f"\nwrote {a.svg}")
    print("\nScan with your Zcash wallet, confirm address and amount yourself, and send.")
    print("ZEC is what you send; the USD figure is an estimate and will drift.")


if __name__ == "__main__":
    try:
        main()
    except TorUnavailable as e:
        sys.exit(str(e))
