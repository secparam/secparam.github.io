#!/bin/sh
# install.sh - fetch the harness and verify it. Minimal input: just run it.
#
# What this does, in full:
#   1. downloads harness.py, verify.py, SHA256SUMS into the CURRENT directory
#   2. checks them against SHA256SUMS
#   3. prints the next command
# What this does NOT do: it never uses sudo, never writes outside this folder,
# never changes any system setting, and never runs harness.py for you. Read it
# before you run it - that is the whole point.
set -eu

base="${1:-https://secparam.com/allegory}"
echo "harness installer"
echo "source: $base"
echo

echo "[1/2] downloading ..."
for f in harness.py verify.py pay.py voice.py launch.py techno.mp3 SHA256SUMS; do
  curl -fsSL -O "$base/$f"
  echo "  got $f"
done
echo

echo "[2/2] verifying checksums ..."
if shasum -a 256 -c SHA256SUMS; then
  echo
  echo "checksums OK."
  echo
  echo "This only proves the files match the list on the same server. For the"
  echo "real check, confirm the fingerprint over your other channel:"
  echo "    python3 verify.py check harness.py      # read in the 24 words"
  echo
  echo "Then start it:"
  echo "    python3 harness.py --check"
else
  echo
  echo "CHECKSUM FAILED. Do not run harness.py - the download is corrupt or altered." >&2
  exit 1
fi
