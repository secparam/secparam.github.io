#!/usr/bin/env python3
"""launch.py - cinematic launcher over the real tools.

Sequence:
  ADDRESS  -> you paste your funding address (one string)
  QR       -> pay.py renders the ZEC payment request; you pay + swap
  WAIT     -> polls your real Venice balance until funds land
  ICEBREAKER -> voice (offline) or typed; verified against harness.py
  EXECUTE  -> morph animation, then harness.py answers a live query

This is a front-end. It runs nothing privileged, generates no images, and the
finale is the text router answering for real. Music is NOT bundled: the --audio-*
options play YOUR OWN local files (afplay, macOS); supply tracks you may use.

  python3 launch.py --address u1... --query "..." [--model <vosk-dir>]
                    [--audio-prep faithful.m4a] [--audio-drop techno.m4a]
"""
import argparse
import os
import random
import subprocess
import sys
import time

import harness
import pay
import verify
import voice

G = "\033[38;5;48m"; DIM = "\033[38;5;29m"; AMBER = "\033[38;5;214m"; R = "\033[0m"
CLEAR = "\033[2J\033[H"


def cue(label):
    print(f"\n{AMBER}  \u266a CUE: {label}{R}  (play it now)\n")


class Audio:
    """Plays a LOCAL file via afplay. Bundles nothing. No-op if no file / no afplay."""
    def __init__(self):
        self.proc = None
    def play(self, path):
        self.stop()
        if path and os.path.exists(path):
            try:
                self.proc = subprocess.Popen(["afplay", path],
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                self.proc = None
    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
        self.proc = None


def _say(text):
    """Optional local TTS via macOS 'say' (offline, on-device). No-op elsewhere."""
    import shutil
    if shutil.which("say"):
        try:
            subprocess.Popen(["say", text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass


def _center(s, w=46):
    return "\n".join(line.center(w) for line in s.split("\n"))


def clockface(hh, mm, ss):
    """Small stylized clock: time readout + a sweeping ring marker."""
    ring = "   .  '  .   "  # 12 slots around an imaginary dial
    pos = ss % 12
    dial = "".join("O" if i == pos else "." for i in range(12))
    t = f"{hh:02d}:{mm:02d}:{ss:02d}"
    box = (f"{G}      . - - - - - .\n"
           f"    /   {dial[:6]}   \\\n"
           f"   |    {G}{t}{G}    |\n"
           f"    \\   {dial[6:]}   /\n"
           f"      ' - - - - - '{R}")
    return _center(box)


def doomsday_clock(audio=None, drop=None):
    """On-screen theater only. ASCII clock -> midnight -> optional rollback -> techno.
    Touches no device: pure terminal animation + optional local TTS."""
    for s in range(59, 54, -1):
        sys.stdout.write(CLEAR + "\n\n"); print(clockface(23, 59, s)); time.sleep(0.18)
    sys.stdout.write(CLEAR + "\n\n\n")
    print(_center(f"{AMBER}O N E   M I N U T E   T O   M I D N I G H T{R}"))
    _say("one minute to midnight. would you like to start rolling back the clock?")
    try:
        ans = input(f"\n{G}> roll back the clock? [y]: {R}").strip().lower()
    except (EOFError, KeyboardInterrupt):
        ans = ""
    if ans != "y":
        print(f"{DIM}the clock holds.{R}"); return
    if audio and drop:
        audio.play(drop)
    for m in range(59, -1, -4):
        sys.stdout.write(CLEAR + "\n\n"); print(clockface(23, m, 0)); time.sleep(0.07)
    sys.stdout.write(CLEAR + "\n\n\n")
    print(_center(f"{G}THE CLOCK IS YOURS{R}")); time.sleep(0.6)


def banner_lines():
    return [f"{DIM}        GENERAL CONTACT UNIT{R}",
            f"{G}         GUNBOAT  DIPLOMAT{R}",
            f"{DIM}         :: LIVE :: ACTIVATED ::{R}"]


def morph(seconds=2.2):
    """Terminal burn-up: scramble glyphs, then resolve to the banner."""
    glyphs = "01<>/\\|=+*#%:."
    rows, target = 7, banner_lines()
    end = time.time() + seconds
    while time.time() < end:
        sys.stdout.write(CLEAR)
        for _ in range(rows):
            sys.stdout.write(G + "".join(random.choice(glyphs) for _ in range(38)) + R + "\n")
        sys.stdout.flush(); time.sleep(0.07)
    sys.stdout.write(CLEAR + "\n\n")
    for ln in target:
        print(ln); time.sleep(0.25)
    print()


def show_qr(address, usd, price):
    zec = None
    if usd is not None:
        p = price or pay.get_price()[0]
        zec = usd / p
        print(f"\n{G}{pay.fmt_zec(zec)} ZEC{R}  {DIM}(~${zec*p:,.0f} USD @ ${p:,.2f}/ZEC){R}\n")
    uri = pay.build_uri(address, zec)
    print(f"{DIM}{uri}{R}\n")
    pay.segno.make(uri, error="m").terminal(compact=True)
    print(f"\n{DIM}scan, confirm address + amount, send. then swap -> USDC -> x402.{R}")


def wait_for_funds(cfg, tries=60, gap=10):
    """Poll a minimal Venice call until it is no longer payment-blocked."""
    print(f"\n{DIM}waiting for Venice balance (ctrl-c to skip)...{R}")
    for i in range(tries):
        meta = {}
        try:
            harness.chat(cfg, "venice", [{"role": "user", "content": "ok"}], iso="probe", meta=meta)
            print(f"{G}  funds detected.{R}")
            return True
        except harness.ApiError as e:
            if e.status != 402:
                raise
        except Exception as e:
            print(f"{DIM}  probe error: {e}{R}")
        time.sleep(gap)
    return False


DEFAULT_QUERY = "In one clear sentence: what makes a zero-knowledge proof zero-knowledge?"


def resolve_address(cli):
    """Address without retyping it: --address, else $ZADDR, else first line of ./address.txt.
    Never baked into the code - you stage it once, locally."""
    if cli:
        return cli
    env = os.environ.get("ZADDR")
    if env:
        return env.strip()
    try:
        with open("address.txt") as f:
            for line in f:
                if line.strip():
                    return line.strip()
    except OSError:
        pass
    sys.exit("no address. Set one once:  echo 'u1youraddr...' > address.txt   "
             "(or export ZADDR=...), then just run: python3 launch.py")


def main():
    ap = argparse.ArgumentParser(description="Cinematic launcher for the harness.")
    ap.add_argument("--address", help="YOUR ZEC address (else $ZADDR, else ./address.txt)")
    ap.add_argument("--query", default=DEFAULT_QUERY, help="the live query to run at the finale")
    ap.add_argument("--usd", type=float, default=100.0)
    ap.add_argument("--price", type=float)
    ap.add_argument("--model", help="vosk model dir (enables voice icebreaker; else you type it)")
    ap.add_argument("--audio-prep", help="local file to play during prep (your own track)")
    ap.add_argument("--audio-drop", default="techno.mp3", help="file played at the drop (bundled original; override with your own)")
    ap.add_argument("--skip-pay", action="store_true", help="skip QR + balance wait (dry run)")
    a = ap.parse_args()
    a.address = resolve_address(a.address)

    cfg = harness.load_config(None)
    audio = Audio()

    sys.stdout.write(CLEAR)
    print(f"{DIM}cold boot // substrate nominal{R}\n")
    cue("O Come All Ye Faithful - Mormon Tabernacle Choir")
    audio.play(a.audio_prep)

    if not a.skip_pay:
        show_qr(a.address, a.usd, a.price)
        if not wait_for_funds(cfg):
            print(f"{AMBER}  no funds yet; continuing to auth anyway.{R}")

    print(f"\n{DIM}authorize with the icebreaker:{R}")
    words = voice.get_icebreaker(a.model)
    ok, msg = verify.compare("harness.py", words)
    if not ok:
        sys.exit(f"{AMBER}icebreaker did not match - not executing.{R}\n{msg}")
    print(f"{G}  icebreaker verified.{R}")

    try:
        go = input(f"\n{G}> EXECUTE? type 'execute': {R}").strip().lower()
    except (EOFError, KeyboardInterrupt):
        go = ""
    if go != "execute":
        sys.exit(f"{DIM}stood down.{R}")

    audio.stop(); morph()
    # on-screen finale: doomsday clock -> rollback drops the techno (your own track or the bundled one)
    doomsday_clock(audio, a.audio_drop)

    answer, name, why, path = harness.run(cfg, a.query)
    print(f"{G}{answer}{R}\n\n{DIM}[{name}: {why}]{R}")
    audio.stop()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\ninterrupted.")
