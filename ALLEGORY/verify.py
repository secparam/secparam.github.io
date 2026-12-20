#!/usr/bin/env python3
"""verify.py - verify a downloaded file against a 24-word fingerprint you carry
on a second channel, by hand.

The 24 words ARE the file's SHA-256, rendered as a BIP39 mnemonic (256 bits of
digest + 8-bit checksum = 24 words). They are not a secret and not a key: anyone
who sees them learns only the hash, which is public. Their job is to be easy to
read aloud, type, or dictate, so the digest reaches this machine over a channel
separate from the file itself.

  verify.py encode FILE                 FILE's hash -> 24 words (what you compare to)
  verify.py check  FILE                 type the 24 words; compares to sha256(FILE)
  verify.py check  FILE --words "..."   words from one string (paste / dictation)
  verify.py check  FILE --words-file P  words from a file (voice-to-text, Morse-to-text, anything)

Entry is keyboard with 4-letter autocomplete, echoed as you go (nothing hidden).
Any method that ends as text works through --words / --words-file, so a mouse-only
or voice front end just has to drop text in a file.

Needs the `mnemonic` package:  pip install mnemonic --break-system-packages
Exit 0 = match, 1 = mismatch or error.
"""
import argparse
import hashlib
import sys

try:
    from mnemonic import Mnemonic
except ImportError:
    sys.exit("verify.py needs the 'mnemonic' package: pip install mnemonic --break-system-packages")

M = Mnemonic("english")
WORDS = M.wordlist                       # 2048 words; each unique in its first 4 letters
PREFIX = {w[:4]: w for w in WORDS}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.digest()


def encode(path):
    """File -> 24-word mnemonic of its SHA-256."""
    return M.to_mnemonic(sha256(path))


def canon(token):
    """One typed token -> its canonical BIP39 word, or None.
    Accepts the full word or any unique prefix (4 letters is always enough)."""
    t = token.strip().lower()
    if not t:
        return None
    if t in PREFIX.values():
        return t
    if t[:4] in PREFIX and (len(t) <= 4 or PREFIX[t[:4]].startswith(t)):
        return PREFIX[t[:4]]
    hits = [w for w in WORDS if w.startswith(t)]
    return hits[0] if len(hits) == 1 else None


def normalize(raw):
    """Free text -> (words, problems). Splits on any whitespace/punctuation run."""
    import re
    words, problems = [], []
    for tok in re.split(r"[^A-Za-z]+", raw):
        if not tok:
            continue
        w = canon(tok)
        (words.append(w) if w else problems.append(tok))
    return words, problems


def compare(path, words):
    """True if the 24 words decode to exactly sha256(path)."""
    try:
        got = M.to_entropy(" ".join(words))      # also checks the BIP39 checksum
    except Exception as e:
        return False, f"not a valid 24-word fingerprint ({e})"
    want = sha256(path)
    return bytes(got) == want, (None if bytes(got) == want else
                                f"MISMATCH\n  file: {want.hex()}\n  words:{bytes(got).hex()}")


def prompt_words():
    """Keyboard entry, echoed, with autocomplete. Enter to finish, or paste all 24 at once."""
    print("Type the 24 words (full word or first 4 letters), space or newline between.")
    print("They echo on screen on purpose. Blank line when done.\n")
    got = []
    while len(got) < 24:
        try:
            line = input(f"{len(got)+1:2}> ")
        except (EOFError, KeyboardInterrupt):
            break
        new, bad = normalize(line)
        for b in bad:
            print(f"   ? '{b}' is not a word or a unique prefix", file=sys.stderr)
        for w in new:
            if len(got) < 24:
                got.append(w)
                print(f"   = {w}")
        if not line.strip() and got:
            break
    return got


def main():
    ap = argparse.ArgumentParser(description="Verify a file against its 24-word SHA-256 fingerprint.")
    ap.add_argument("action", choices=["encode", "check"])
    ap.add_argument("file")
    ap.add_argument("--words", help="the 24 words as one string")
    ap.add_argument("--words-file", help="read the 24 words from this file")
    a = ap.parse_args()

    if a.action == "encode":
        print(encode(a.file))
        return

    if a.words_file:
        with open(a.words_file) as f:
            words, bad = normalize(f.read())
    elif a.words is not None:
        words, bad = normalize(a.words)
    else:
        words, bad = prompt_words(), []

    if len(words) != 24:
        sys.exit(f"need 24 words, got {len(words)}" + (f" (unrecognized: {', '.join(bad)})" if bad else ""))
    ok, msg = compare(a.file, words)
    if ok:
        print("OK - the file matches the fingerprint. Safe to run.")
        sys.exit(0)
    sys.exit(msg)


if __name__ == "__main__":
    main()
