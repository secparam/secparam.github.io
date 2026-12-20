#!/usr/bin/env python3
"""voice.py - read the 24-word icebreaker aloud; transcribe it OFFLINE.

Privacy: transcription uses the offline vosk recognizer. No audio and no text
leave the machine - never a cloud speech API. If vosk, a model, or a working mic
is missing, this falls back to typed entry (verify.prompt_words).

macOS: the first run triggers the microphone-permission prompt. You must click
Allow for the Terminal app. That Allow is yours to give; this script can't.

The icebreaker is a public fingerprint, not a secret, so a mis-heard word simply
fails verify.py's checksum - voice is a convenience, the checksum is the gate.

Needs (optional):  pip install vosk sounddevice  + a vosk model directory
  voice.py --model ~/vosk-model-small-en-us   # listen, map, print 24 words
  voice.py --text "fee first clip ..."        # map an existing transcript
"""
import argparse
import sys

import verify   # canon(), normalize(), prompt_words(), WORDS


def transcript_to_words(text):
    """Map a free-text transcript to canonical BIP39 words (+ leftovers)."""
    # spoken numbers and filler that dictation sprinkles in are dropped by normalize,
    # which keeps only tokens that resolve to a BIP39 word or unique prefix.
    return verify.normalize(text)


def listen(model_dir, want=24, seconds=60):
    """Stream the mic through vosk until `want` words resolve. Returns a word list.
    Raises RuntimeError if the audio stack is unavailable (caller falls back)."""
    try:
        import json, queue
        import sounddevice as sd
        from vosk import Model, KaldiRecognizer
    except Exception as e:
        raise RuntimeError(f"voice stack unavailable ({e}); install vosk + sounddevice")
    try:
        model = Model(model_dir)
    except Exception as e:
        raise RuntimeError(f"could not load vosk model at {model_dir}: {e}")

    q = queue.Queue()
    def cb(indata, frames, t, status): q.put(bytes(indata))

    words, seen = [], set()
    rec = KaldiRecognizer(model, 16000)
    print("listening... read the words steadily, three at a time.\n", file=sys.stderr)
    try:
        with sd.RawInputStream(samplerate=16000, blocksize=8000, dtype="int16",
                               channels=1, callback=cb):
            import time
            end = time.time() + seconds
            while len(words) < want and time.time() < end:
                data = q.get()
                chunk = ""
                if rec.AcceptWaveform(data):
                    chunk = json.loads(rec.Result()).get("text", "")
                else:
                    chunk = json.loads(rec.PartialResult()).get("partial", "")
                if not chunk:
                    continue
                new, _ = transcript_to_words(chunk)
                for w in new:
                    key = (len(words), w)
                    if len(words) < want and key not in seen:
                        seen.add(key); words.append(w)
                        print(f"  {len(words):2}. {w.upper()}", file=sys.stderr)
    except Exception as e:
        raise RuntimeError(f"microphone capture failed ({e})")
    return words[:want]


def get_icebreaker(model_dir=None, want=24):
    """Voice if possible, else typed. Always returns a list of up to `want` words."""
    if model_dir:
        try:
            w = listen(model_dir, want)
            if len(w) == want:
                return w
            print(f"only caught {len(w)}/{want} by voice; finish by typing.", file=sys.stderr)
        except RuntimeError as e:
            print(f"voice unavailable: {e}\nfalling back to typing.", file=sys.stderr)
    return verify.prompt_words()


def main():
    ap = argparse.ArgumentParser(description="Speak or type the 24-word icebreaker.")
    ap.add_argument("--model", help="path to a vosk model directory (enables voice)")
    ap.add_argument("--text", help="map this transcript instead of listening")
    a = ap.parse_args()
    if a.text is not None:
        words, bad = transcript_to_words(a.text)
        print(" ".join(words))
        if bad:
            print("unmapped: " + ", ".join(bad), file=sys.stderr)
        return
    words = get_icebreaker(a.model)
    print(" ".join(words))


if __name__ == "__main__":
    main()
