#!/usr/bin/env python3
"""
Synced dial-tone / DTMF / handshake sound for the VirtualBox + ATduck setup.

How it fits in:
    Windows XP (VirtualBox COM1, TCP) --> this script (127.0.0.1:5556)
                                       --> ATduck (127.0.0.1:5555)

ATduck itself is silent. This tiny proxy just forwards the serial bytes
unchanged, but watches for XP's ATDT dial command and, the moment XP sends
it, plays a generated WAV on the host: dial tone, DTMF beeps for the number
being dialled, ringback, answer tone and a handshake screech. No delay is
added to the connection, so PPP negotiation happens underneath the sound,
roughly like a real modem speaker.

Usage (host computer, Python 3, no extra packages):
    1. Start ATduck first (e.g. in Cygwin: ./atduck -l localhost:5555),
       or just use start-xp-dialup-cygwin.bat, which starts both.
    2. Run this script with Windows Python (not Cygwin Python, or the
       winsound playback will not work):
         python xp-dialtone-proxy.py --profile usr
    3. In VirtualBox, point the XP VM's COM1 TCP address at 127.0.0.1:5556
       (instead of 5555), with "Connect to existing pipe/socket" checked.
    4. Dial from XP as before (number 5555). Ctrl+C stops the proxy.

Options: --listen-port, --upstream-port, --no-sound (forward only),
--profile generic|usr (usr = U.S. Robotics 56K V.90-style handshake
with the signature DIL "bong" sequence).
"""

import argparse
import datetime
import math
import os
import random
import re
import select
import socket
import struct
import subprocess
import sys
import threading
import time
import wave

SAMPLE_RATE = 22050
WAIT_FOR_SOUND = False  # hold the dial command until sound finishes
BUSY_CHANCE = 0  # percent chance a dial fails with a busy signal
# Talking phone book: dial these numbers in XP Phone Dialer/HyperTerminal.
# 5555 stays dial-up internet; every other number is answered here with
# dial tone + ringing + a voice service, then a clean hang-up.
PHONE_BOOK = {
    "1234": ("Sound Test Service", "phone-1234.wav"),
    "100": ("Speaking Clock", "phone-100.wav"),
    "200": ("Weather Service", "phone-200.wav"),
    "300": ("Joke Line", "phone-300.wav"),
    "400": ("Haskovo News headlines", "phone-400.wav"),
    "500": ("Modem Song line", "phone-500.wav"),
    "700": ("Answering Machine - leave a message", "phone-700-greeting.wav"),
    "701": ("Answering Machine - play last message", "phone-701-playback.wav"),
    "800": ("Balkan Online Customer Service (English)", "phone-en-menu.wav"),
    "801": ("Balkan Online FAQ English (direct)", "phone-en-faq.wav"),
    "802": ("Balkan Online Live Agent English (direct)", "phone-en-queue.wav"),
    "810": ("Balkan Online Customer Service (Bulgarian)", "phone-bg-menu.wav"),
    "811": ("Balkan Online FAQ Bulgarian (direct)", "phone-bg-faq.wav"),
    "812": ("Balkan Online Live Agent Bulgarian (direct)", "phone-bg-queue.wav"),
    "20053": ("Tanyu greeting - Dial-Up Simulation", "phone-20053-greeting.wav"),
}
PHONE_UNKNOWN = ("Not in service", "phone-unknown.wav")
BUSY_SOUND = None  # path to busy-sound.wav next to this script
UPSTREAM = ("127.0.0.1", 5555)  # ATduck address, set in main()
CUSTOM_SOUND = None  # path to a real recording (dialup-sound.wav)
PREGENERATED = {}  # (number, profile) -> wav path, filled at startup so
# the sound starts the instant XP dials instead of after generation
DTMF = {
    "1": (697, 1209), "2": (697, 1336), "3": (697, 1477),
    "4": (770, 1209), "5": (770, 1336), "6": (770, 1477),
    "7": (852, 1209), "8": (852, 1336), "9": (852, 1477),
    "*": (941, 1209), "0": (941, 1336), "#": (941, 1477),
}


def tone(samples, freqs, seconds, volume=0.35):
    n = int(SAMPLE_RATE * seconds)
    fade = min(int(SAMPLE_RATE * 0.01), n // 2)
    for i in range(n):
        t = i / SAMPLE_RATE
        value = sum(math.sin(2 * math.pi * f * t) for f in freqs) / len(freqs)
        envelope = 1.0
        if i < fade:
            envelope = i / fade
        elif i > n - fade:
            envelope = (n - i) / fade
        samples.append(volume * envelope * value)


def silence(samples, seconds):
    samples.extend([0.0] * int(SAMPLE_RATE * seconds))


def handshake_noise(samples, seconds=2.6):
    """Rough screech: chirps over band-ish noise, fading out at the end."""
    rng = random.Random(56)
    n = int(SAMPLE_RATE * seconds)
    smoothed = 0.0
    for i in range(n):
        t = i / SAMPLE_RATE
        progress = i / n
        chirp_freq = 1200 + 1400 * math.sin(2 * math.pi * 2.2 * t)
        chirp = 0.22 * math.sin(2 * math.pi * chirp_freq * t)
        smoothed = 0.72 * smoothed + 0.28 * rng.uniform(-1, 1)
        noise = 0.5 * smoothed
        envelope = min(1.0, i / (SAMPLE_RATE * 0.15)) * (1.0 - 0.55 * progress)
        samples.append(envelope * (chirp + noise))


def chirp(samples, start_freq, end_freq, seconds, volume=0.28):
    n = int(SAMPLE_RATE * seconds)
    phase = 0.0
    for i in range(n):
        freq = start_freq + (end_freq - start_freq) * (i / n)
        phase += 2 * math.pi * freq / SAMPLE_RATE
        envelope = min(1.0, i / (SAMPLE_RATE * 0.02),
                       (n - i) / (SAMPLE_RATE * 0.02))
        samples.append(volume * envelope * math.sin(phase))


def noise_burst(samples, seconds, volume=0.4, seed=7, lowpass=0.72):
    rng = random.Random(seed)
    n = int(SAMPLE_RATE * seconds)
    smoothed = 0.0
    for i in range(n):
        smoothed = lowpass * smoothed + (1 - lowpass) * rng.uniform(-1, 1)
        envelope = min(1.0, i / (SAMPLE_RATE * 0.03),
                       (n - i) / (SAMPLE_RATE * 0.05))
        # a faint carrier under the scrambled-data hiss
        carrier = 0.12 * math.sin(2 * math.pi * 1800 * i / SAMPLE_RATE)
        samples.append(volume * envelope * (smoothed + carrier))


def usr_bong(samples, base=620, seconds=0.85, volume=0.5):
    """The U.S. Robotics V.90 DIL 'bong': a deep FM tone that sweeps
    down and rings out, like a struck spring."""
    n = int(SAMPLE_RATE * seconds)
    phase = 0.0
    for i in range(n):
        t = i / SAMPLE_RATE
        progress = i / n
        freq = base * (1.0 - 0.45 * progress) \
            + 90 * math.sin(2 * math.pi * 9 * t) * (1 - progress)
        phase += 2 * math.pi * freq / SAMPLE_RATE
        decay = math.exp(-3.2 * progress)
        value = (math.sin(phase)
                 + 0.45 * math.sin(2 * phase) * decay
                 + 0.2 * math.sin(3.01 * phase) * decay)
        samples.append(volume * decay * value / 1.4)


def usr_handshake(samples):
    """U.S. Robotics 56K (V.90) style sequence after the answer tone:
    V.8 negotiation warble, V.34 ranging chirps, scrambled-data bursts,
    then the signature DIL bongs before final training hiss."""
    # V.8 capability exchange: alternating warble tones
    for _ in range(3):
        tone(samples, (1375,), 0.18, 0.22)
        tone(samples, (2002,), 0.18, 0.22)
    silence(samples, 0.12)
    # ranging signals: rising then falling chirps
    chirp(samples, 600, 2800, 0.55)
    chirp(samples, 2800, 600, 0.55)
    silence(samples, 0.15)
    noise_burst(samples, 1.1, seed=11)       # scrambled data
    silence(samples, 0.1)
    chirp(samples, 900, 2400, 0.4, 0.22)
    noise_burst(samples, 0.8, seed=23)
    silence(samples, 0.2)
    # DIL sequence: the famous USR bongs, each lower and longer
    usr_bong(samples, base=700, seconds=0.7)
    silence(samples, 0.08)
    usr_bong(samples, base=620, seconds=0.85)
    silence(samples, 0.08)
    usr_bong(samples, base=540, seconds=1.1, volume=0.55)
    silence(samples, 0.15)
    noise_burst(samples, 1.4, volume=0.32, seed=42)  # final training
    silence(samples, 0.1)
    tone(samples, (2100,), 0.12, 0.18)       # last blip, then CONNECT
    silence(samples, 0.2)


def make_wav(number, profile="generic"):
    digits = [c for c in number if c in DTMF] or list("5555")
    samples = []
    tone(samples, (350, 440), 0.9)          # dial tone
    silence(samples, 0.15)
    for digit in digits:                     # DTMF dialling
        tone(samples, DTMF[digit], 0.13)
        silence(samples, 0.09)
    silence(samples, 0.35)
    tone(samples, (440, 480), 0.7, 0.22)     # ringback
    silence(samples, 0.25)
    if profile == "usr":
        tone(samples, (2100,), 1.6, 0.3)     # long V.90 answer tone
        silence(samples, 0.15)
        usr_handshake(samples)
        filename = f"usr-56k-{''.join(digits)}.wav"
    else:
        tone(samples, (2100,), 0.9, 0.3)     # answer tone
        tone(samples, (2250,), 0.35, 0.25)
        handshake_noise(samples)              # screech
        filename = f"dialtone-{''.join(digits)}.wav"
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)
    with wave.open(path, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        frames = b"".join(
            struct.pack("<h", int(max(-1.0, min(1.0, s)) * 32767))
            for s in samples
        )
        wav.writeframes(frames)
    return path


def play(path):
    try:
        if sys.platform.startswith("win"):
            import winsound
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
        elif sys.platform == "darwin":
            subprocess.Popen(["afplay", path],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            for player in ("paplay", "aplay", "ffplay"):
                try:
                    args = [player, path]
                    if player == "ffplay":
                        args = [player, "-nodisp", "-autoexit", "-loglevel",
                                "quiet", path]
                    subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
                    break
                except FileNotFoundError:
                    continue
    except Exception as exc:  # sound must never break the connection
        print(f"[sound] could not play {path}: {exc}", file=sys.stderr)


def stop_sound():
    """Stop playback immediately (Windows/winsound, where XP's host is)."""
    try:
        if sys.platform.startswith("win"):
            import winsound
            winsound.PlaySound(None, winsound.SND_PURGE)
    except Exception:
        pass


def sound_duration(path):
    try:
        import wave
        with wave.open(path, "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except Exception:
        return 0


def restart_modem():
    """Restart ATduck in Cygwin (console prompt: Y)."""
    import os, subprocess
    for base in (r"C:\cygwin", r"C:\cygwin64"):
        bash = os.path.join(base, "bin", "bash.exe")
        if os.path.isfile(bash):
            print("[restart] restarting modem (ATduck)...")
            subprocess.Popen([bash, "-l", "-c",
                              "pkill -f atduck; sleep 1; "
                              "cd ~/atduck && ./atduck -l localhost:5555"])
            return
    print("[restart] Cygwin not found; restart ATduck manually.")


def console_prompt(state_holder):
    """After a failure, offer: Y = restart modem, R = restart phone line."""
    state = state_holder.get("state")
    if state is not None:
        if state.get("prompt_open"):
            return
        state["prompt_open"] = True
    try:
        _console_prompt(state_holder)
    finally:
        if state is not None:
            state["prompt_open"] = False


def _console_prompt(state_holder):
    print("\nLine problem. Type Y + Enter to restart the modem, "
          "R + Enter to restart the phone line, or just dial again in XP.")
    try:
        answer = input("> ").strip().upper()
    except EOFError:
        return
    if answer == "Y":
        restart_modem()
        print("[restart] modem restarted - dial again in XP.")
    elif answer == "R":
        state = state_holder.get("state")
        if state is not None:
            state["dialled"] = False
            state["escaped"] = False
        print("[restart] phone line reset - dial again in XP.")


def reset_line(state, cancel_drop=True):
    """Back to command mode, ready for XP to dial again on the same socket."""
    state["dialled"] = False
    state["connected"] = False
    state["escaped"] = False
    state["drop_scheduled"] = False
    if cancel_drop:
        timer = state.pop("drop_timer", None)
        if timer is not None:
            timer.cancel()
        state["drop_generation"] = state.get("drop_generation", 0) + 1


def schedule_line_drop(state, src, dst):
    """20% chance the connected line drops after 15-30 minutes.

    A drop must look like a real modem losing carrier: send NO CARRIER to
    XP and close only the ATduck side. Closing the XP socket as well (the
    old behaviour) kills VirtualBox's serial link, so XP could not redial
    at all afterwards.
    """
    import random
    if state.get("drop_scheduled"):
        return
    state["drop_scheduled"] = True
    if random.random() * 100 >= 20:
        print("[line] this connection will stay up (no drop rolled)")
        return
    delay = random.uniform(15 * 60, 30 * 60)
    generation = state.get("drop_generation", 0)
    print(f"[line] a rare line drop is scheduled in {delay/60:.0f} minutes")

    def drop():
        if state.get("drop_generation", 0) != generation:
            return  # that connection already ended; never drop a later one
        if not state.get("connected"):
            return
        print("\n[line] LINE DROPPED - connection lost. "
              "XP should warn and offer redial.")
        upstream = state.get("upstream")
        state["upstream"] = None
        reset_line(state, cancel_drop=False)
        state["drop_timer"] = None
        try:
            src.sendall(b"\r\nNO CARRIER\r\n")
        except OSError:
            pass
        if upstream is not None:
            try:
                upstream.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                upstream.close()
            except OSError:
                pass
        threading.Thread(target=console_prompt,
                         args=({"state": state},), daemon=True).start()

    timer = threading.Timer(delay, drop)
    timer.daemon = True
    timer.start()
    state["drop_timer"] = timer


def upstream_pump(state, client):
    """ATduck -> XP, following state["upstream"] as it is replaced."""
    tail = b""
    while True:
        upstream = state.get("upstream")
        if upstream is None:
            time.sleep(0.2)
            continue
        try:
            ready, _, _ = select.select([upstream], [], [], 0.5)
        except (OSError, ValueError):
            time.sleep(0.2)
            continue
        if not ready:
            continue
        try:
            data = upstream.recv(4096)
        except OSError:
            data = b""
        if not data:
            if state.get("upstream") is upstream:
                state["upstream"] = None
                if state.get("dialled"):
                    was_connected = state.get("connected")
                    print("[hangup] modem session ended")
                    reset_line(state)
                    if was_connected:
                        # Tell XP the carrier is gone, but keep its socket
                        # open so it can redial without restarting anything.
                        try:
                            client.sendall(b"\r\nNO CARRIER\r\n")
                        except OSError:
                            pass
            time.sleep(0.2)
            continue
        # CONNECT / NO CARRIER can be split across TCP packets, so search
        # the previous tail plus this chunk (forwarding is never delayed).
        window = tail + data
        tail = window[-16:]
        if b"CONNECT" in window and state.get("dialled") \
                and not state.get("connected"):
            state["connected"] = True
            schedule_line_drop(state, client, upstream)
        if state.get("dialled") and b"NO CARRIER" in window:
            reset_line(state)
            print("[hangup] ATduck reported NO CARRIER; "
                  "next dial will sound again")
        try:
            client.sendall(data)
        except OSError:
            return


# ---- Voice modem: answering machine (700/701) + customer service (800) ----
def _here(fname):
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), fname)

def play_call(src, fname, sound=True, allow_keys=""):
    """Play a WAV on host speakers; poll XP for keypad digits / hang-up.
    Returns (status, key): status = done|key|hangup|closed."""
    path = _here(fname)
    if not os.path.isfile(path):
        print(f"[voice] WARNING: {fname} missing next to proxy")
        return ("done", None)
    if sound:
        play(path)
    deadline = time.monotonic() + sound_duration(path)
    pending = b""
    while time.monotonic() < deadline:
        ready, _, _ = select.select([src], [], [], min(0.1, max(0, deadline-time.monotonic())))
        if not ready:
            continue
        chunk = src.recv(4096)
        if not chunk:
            stop_sound(); return ("closed", None)
        pending += chunk
        upper = pending.upper()
        if b"+++" in upper or b"ATH" in upper:
            stop_sound(); return ("hangup", None)
        for ch in pending.decode("ascii", "ignore"):
            if ch in allow_keys:
                stop_sound()
                if sound and os.path.isfile(_here("phone-keypad.wav")):
                    play(_here("phone-keypad.wav"))
                    time.sleep(0.3)
                return ("key", ch)
        pending = b""
    return ("done", None)

def wait_key(src, seconds, allow_keys):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        ready, _, _ = select.select([src], [], [], min(0.2, max(0, deadline-time.monotonic())))
        if not ready:
            continue
        chunk = src.recv(4096)
        if not chunk:
            return ("closed", None)
        upper = chunk.upper()
        if b"+++" in upper or b"ATH" in upper:
            return ("hangup", None)
        for ch in chunk.decode("ascii", "ignore"):
            if ch in allow_keys:
                if os.path.isfile(_here("phone-keypad.wav")):
                    play(_here("phone-keypad.wav"))
                    time.sleep(0.3)
                return ("key", ch)
    return ("timeout", None)

def record_message(src, seconds=30):
    """Record host microphone (Windows MCI) until # key, hang-up or timeout.
    Saves message-YYYYMMDD-HHMMSS.wav next to proxy. Returns path or None."""
    import datetime
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = _here(f"message-{stamp}.wav")
    print(f"[answering] recording from host microphone -> {os.path.basename(out)}")
    print("[answering] speak now; press # in XP keypad or hang up to save")
    if sys.platform.startswith("win"):
        try:
            import ctypes
            mci = ctypes.windll.winmm.mciSendStringW
            def cmd(c):
                buf = ctypes.create_unicode_buffer(256)
                return mci(c, buf, 256, None)
            cmd("close rec")
            cmd("open new type waveaudio alias rec")
            cmd("set rec time format ms bitspersample 16 channels 1 samplespersec 44100 bytespersec 88200 alignment 2")
            cmd("record rec")
            status, _k = wait_key(src, seconds, "#")
            cmd("stop rec")
            cmd(f'save rec "{out}"')
            cmd("close rec")
            if status == "closed":
                return None
            return out if os.path.isfile(out) else None
        except Exception as exc:
            print(f"[answering] microphone recording failed: {exc}")
            return None
    # Non-Windows fallback (testing): wait, then write a silent placeholder.
    status, _k = wait_key(src, min(seconds, 3), "#")
    if status == "closed":
        return None
    with wave.open(out, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(44100)
        w.writeframes(b"\x00\x00" * 44100)
    return out


def balkan_call(src, number, sound):
    """Balkan Online customer service. 800/801/802 English, 810/811/812 Bulgarian."""
    lang = "bg" if number.startswith("81") else "en"
    def F(name):
        return f"phone-{lang}-{name}.wav"
    def end_call(goodbye=True):
        if goodbye:
            play_call(src, F("goodbye"), sound)
        play_call(src, "phone-busy-tone.wav", sound)
        try: src.sendall(b"\r\nNO CARRIER\r\n")
        except OSError: return False
        return True
    def agent_session():
        # Queue: bot line, hold music, please-wait voice, waiting dial tone,
        # repeating until random wait (up to 2 minutes) is over.
        play_call(src, F("queue"), sound)
        wait_total = random.uniform(25, 120)
        print(f"[balkan] queue wait {wait_total:.0f}s")
        waited = 0.0
        cycle = [("phone-hold-dialtone-mix.wav", 20), (f"phone-please-wait-{lang}.wav", 13.5),
                 ("phone-hold-dialtone-mix.wav", 20)]
        while waited < wait_total:
            for fname, dur in cycle:
                if waited >= wait_total:
                    break
                st, _ = play_call(src, fname, sound)
                if st in ("hangup", "closed"):
                    return st != "closed"
                waited += dur
        # Working hours Mon-Fri 09:00-18:00 Bulgarian time (host clock).
        now = datetime.datetime.now()
        if now.weekday() >= 5 or not (9 <= now.hour < 18):
            print("[balkan] out of working hours - voicemail")
            play_call(src, "phone-bg-voicemail.wav" if lang == "bg" else "phone-voicemail.wav", sound)
            play_call(src, F("not-available"), sound)
            play_call(src, F("out-hours"), sound)
            return end_call(goodbye=False)

        def read_chat_line(timeout=60):
            """Read a typed line (echoed) or a single digit key. Returns (status, text)."""
            buf = b""
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                ready, _, _ = select.select([src], [], [], 0.2)
                if not ready:
                    continue
                chunk = src.recv(4096)
                if not chunk:
                    return "closed", ""
                if b"ATH" in chunk.upper() or b"+++" in chunk:
                    return "hangup", ""
                for byte in chunk:
                    ch = bytes([byte])
                    if ch in (b"\r", b"\n"):
                        if buf.strip():
                            try: src.sendall(b"\r\n")
                            except OSError: return "closed", ""
                            return "line", buf.decode("utf-8", "ignore").strip()
                        continue
                    if byte in (8, 127):
                        if buf:
                            buf = buf[:-1]
                            try: src.sendall(b"\b \b")
                            except OSError: return "closed", ""
                        continue
                    buf += ch
                    try: src.sendall(ch)
                    except OSError: return "closed", ""
                    # single digit with nothing else typed = keypad press
                    if len(buf) == 1 and buf.decode("ascii", "ignore") in "12345670":
                        # give a moment: if more chars come it's a typed line
                        ready2, _, _ = select.select([src], [], [], 0.6)
                        if not ready2:
                            try: src.sendall(b"\r\n")
                            except OSError: return "closed", ""
                            return "key", buf.decode()
            return "timeout", ""
        def chat_answer(text):
            t = text.lower()
            rules = [
                (["slow", "baven", "бавен", "бавна", "speed"], "agent-1"),
                (["busy", "zaeto", "заето"], "agent-2"),
                (["login", "password", "username", "parola", "парола", "влез", "vlez"], "agent-3"),
                (["price", "plan", "cost", "cena", "цена", "план"], "agent-4"),
                (["hello", "hi", "zdravei", "здравей", "hey"], None),
                (["bye", "goodbye", "dovijdane", "довиждане"], "bye"),
                (["thank", "blagodarya", "благодаря", "merci"], "thanks"),
            ]
            for words, topic in rules:
                if any(w in t for w in words):
                    return topic
            return "unknown"
        agent_no = random.randint(1, 10)
        print(f"[balkan] agent {agent_no} picked up ({lang})")
        st, key = play_call(src, F(f"agent-hello-{agent_no}"), sound, allow_keys="12345670")
        if st == "done":
            st, key = play_call(src, F("agent-menu"), sound, allow_keys="12345670")
        try:
            src.sendall(b"\r\n[Balkan Online chat] Type your question and press Enter, or press 1-6 / 0.\r\n> ")
        except OSError:
            return False
        while True:
            if st in ("hangup", "closed"):
                return st != "closed"
            if st != "key":
                st, key = read_chat_line(60)
                if st == "line":
                    topic = chat_answer(key)
                    if topic == "bye":
                        return end_call()
                    if topic in ("agent-1", "agent-2", "agent-3", "agent-4"):
                        st, key = play_call(src, F(topic), sound, allow_keys="12345670")
                    elif topic == "thanks":
                        try: src.sendall(b"Agent: You are welcome! Anything else?\r\n> ")
                        except OSError: return False
                        st, key = "chat", ""
                    elif topic is None:
                        try: src.sendall(b"Agent: Hello! How can I help you today?\r\n> ")
                        except OSError: return False
                        st, key = "chat", ""
                    else:
                        try: src.sendall(b"Agent: I can help with slow internet, busy signal, login, prices and plans. Please type one of those, or press 1-6.\r\n> ")
                        except OSError: return False
                        st, key = "chat", ""
                    if st == "done":
                        try: src.sendall(b"> ")
                        except OSError: return False
                        st, key = "chat", ""
                    continue
            if st in ("hangup", "closed"):
                return st != "closed"
            if st == "timeout" or key == "0":
                return end_call()
            if key in "1234":
                st, key = play_call(src, F(f"agent-{key}"), sound, allow_keys="12345670")
                if st == "done":
                    st, key = play_call(src, F("agent-again"), sound, allow_keys="12345670")
            elif key == "5":
                play_call(src, "phone-transfer-bg.wav", sound)
                play_call(src, "phone-waiting-tone-10.wav", sound)
                st, key = play_call(src, "phone-bg-specialist.wav", sound, allow_keys="12345670")
                if st == "done":
                    st, key = play_call(src, F("agent-again"), sound, allow_keys="12345670")
            elif key == "7":
                try: src.sendall(b"\r\n[Balkan Online chat] Type your question and press Enter.\r\n> ")
                except OSError: return False
                st, key = "chat", ""
                continue
            elif key == "6":
                play_call(src, "phone-transfer-en.wav", sound)
                play_call(src, "phone-waiting-tone-10.wav", sound)
                st, key = play_call(src, "phone-en-specialist.wav", sound, allow_keys="12345670")
                if st == "done":
                    st, key = play_call(src, F("agent-again"), sound, allow_keys="12345670")
    # Answer first so XP leaves 'waiting for answer' and keypad can work.
    try: src.sendall(b"\r\nCONNECT 56000\r\n")
    except OSError: return False
    # UK dial tone, over 15 seconds, while connecting to customer service.
    st, _ = play_call(src, "phone-uk-dialtone-16.wav", sound)
    if st in ("hangup", "closed"):
        return st != "closed"
    if number in ("801", "811"):
        play_call(src, F("faq"), sound)
        return end_call()
    if number in ("802", "812"):
        return agent_session()
    while True:
        st, key = play_call(src, F("menu"), sound, allow_keys="1230")
        if st in ("hangup", "closed"):
            return st != "closed"
        if st != "key":
            st, key = wait_key(src, 10, "1230")
            if st in ("hangup", "closed"):
                return st != "closed"
            if st == "timeout":
                play_call(src, F("noinput"), sound)
                continue
        if key == "0":
            return end_call()
        if key == "3":
            continue
        if key == "2":
            st, key2 = play_call(src, F("faq"), sound, allow_keys="130")
            if st in ("hangup", "closed"):
                return st != "closed"
            if st != "key":
                st, key2 = wait_key(src, 10, "130")
            if key2 == "0":
                return end_call()
            if key2 != "1":
                continue
            key = "1"
        if key == "1":
            st, key = play_call(src, F("help-menu"), sound, allow_keys="123450")
            if st in ("hangup", "closed"):
                return st != "closed"
            if st != "key":
                st, key = wait_key(src, 10, "123450")
            if st in ("hangup", "closed"):
                return st != "closed"
            if st == "timeout":
                continue
            if key == "0":
                return end_call()
            st, key = play_call(src, F(f"help-{key}"), sound, allow_keys="130")
            if st in ("hangup", "closed"):
                return st != "closed"
            if st != "key":
                st, key = play_call(src, F("agent-offer"), sound, allow_keys="130")
            if st != "key":
                st, key = wait_key(src, 10, "130")
            if st in ("hangup", "closed"):
                return st != "closed"
            if key == "0":
                return end_call()
            if key == "1":
                return agent_session()
            continue
    return True

def voice_call(src, number, sound):
    """Handle 700 / 701 / Balkan Online. Returns True if XP socket still open."""
    if number in ("800", "801", "802", "810", "811", "812"):
        return balkan_call(src, number, sound)
    if number == "20053":
        play_call(src, "phone-uk-dialtone-16.wav", sound)
        st, _ = play_call(src, "phone-20053-greeting.wav", sound)
        if st in ("hangup", "closed"):
            return st != "closed"
        play_call(src, "phone-busy-tone.wav", sound)
        try: src.sendall(b"\r\nNO CARRIER\r\n")
        except OSError: return False
        return True
    if number == "700":
        st, _ = play_call(src, "phone-700-greeting.wav", sound)
        if st in ("hangup", "closed"):
            return st != "closed"
        play_call(src, "phone-beep.wav", sound)
        saved = record_message(src, 30)
        if saved:
            print(f"[answering] message saved: {os.path.basename(saved)}; dial 701 to play it")
            play_call(src, "phone-700-saved.wav", sound)
        play_call(src, "phone-busy-tone.wav", sound)
        try: src.sendall(b"\r\nNO CARRIER\r\n")
        except OSError: return False
        return True
    if number == "701":
        import glob
        msgs = sorted(glob.glob(_here("message-*.wav")))
        if not msgs:
            play_call(src, "phone-701-nomessage.wav", sound)
        else:
            play_call(src, "phone-701-playback.wav", sound)
            latest = msgs[-1]
            print(f"[answering] playing {os.path.basename(latest)}")
            if sound: play(latest)
            deadline = time.monotonic() + sound_duration(latest)
            while time.monotonic() < deadline:
                ready, _, _ = select.select([src], [], [], 0.2)
                if ready:
                    chunk = src.recv(4096)
                    if not chunk:
                        stop_sound(); return False
                    if b"ATH" in chunk.upper() or b"+++" in chunk.upper():
                        stop_sound(); break
        play_call(src, "phone-busy-tone.wav", sound)
        try: src.sendall(b"\r\nNO CARRIER\r\n")
        except OSError: return False
        return True
    if number in ("800", "801", "802"):
        # XP Phone Dialer will not send keypad digits while it shows
        # 'waiting for answer', so answer the call FIRST. CONNECT makes
        # XP show the call picked up and enables the keypad.
        try: src.sendall(b"\r\nCONNECT 56000\r\n")
        except OSError: return False
        print("[customer] call answered - CONNECT sent first so XP keypad works")
        if number == "801":
            play_call(src, "phone-800-customer-faq.wav", sound)
            try: src.sendall(b"\r\nNO CARRIER\r\n")
            except OSError: return False
            return True
        if number == "802":
            key = "1"
            # fall through to agent below by simulating menu choice
            st = "key"
            # jump: set a flag handled after menu block
            number = "800"
            # use goto-like: play connecting + waiting + agent
            play_call(src, "phone-800-customer-connecting.wav", sound)
            st2, _ = play_call(src, "phone-800-waiting-dialtone.wav", sound)
            if st2 in ("hangup", "closed"):
                return st2 != "closed"
            answers = {"1": "phone-800-agent-slow.wav",
                       "2": "phone-800-agent-busy.wav",
                       "3": "phone-800-agent-login.wav",
                       "4": "phone-800-agent-prices.wav"}
            st, key = play_call(src, "phone-800-agent-hello.wav", sound, allow_keys="12340")
            while True:
                if st in ("hangup", "closed"):
                    return st != "closed"
                if st != "key":
                    st, key = wait_key(src, 30, "12340")
                if st in ("hangup", "closed"):
                    return st != "closed"
                if st == "timeout" or key == "0":
                    break
                st, key = play_call(src, answers[key], sound, allow_keys="12340")
            play_call(src, "phone-800-agent-goodbye.wav", sound)
            try: src.sendall(b"\r\nNO CARRIER\r\n")
            except OSError: return False
            return True
        # Customer service: menu -> FAQ (2) or live agent (1).
        # No modem handshake sound anywhere in this call: only telephone
        # dial tone while waiting for the agent, as requested.
        while True:
            st, key = play_call(src, "phone-800-menu.wav", sound, allow_keys="123")
            if st in ("hangup", "closed"):
                return st != "closed"
            if st != "key":
                st, key = wait_key(src, 8, "123")
                if st in ("hangup", "closed"):
                    return st != "closed"
                if st == "timeout":
                    # Phone Dialer keypad may never send digits: do not
                    # loop the menu forever, connect to the agent.
                    print("[customer] no key received - auto-connecting to agent")
                    key = "1"
            if key == "3":
                continue
            if key == "2":
                st, key2 = play_call(src, "phone-800-customer-faq.wav", sound, allow_keys="13")
                if st in ("hangup", "closed"):
                    return st != "closed"
                if key2 == "3":
                    continue
                if key2 != "1":
                    st, key2 = wait_key(src, 20, "13")
                    if st in ("hangup", "closed"):
                        return st != "closed"
                    if key2 == "3":
                        continue
                    if key2 != "1":
                        continue
                key = "1"
            if key == "1":
                play_call(src, "phone-800-customer-connecting.wav", sound)
                print("[customer] waiting for agent - telephone dial tone (no modem sound)")
                st, _ = play_call(src, "phone-800-waiting-dialtone.wav", sound)
                if st in ("hangup", "closed"):
                    return st != "closed"
                # Agent picks up: CONNECT tells XP the call was answered,
                # so Phone Dialer leaves 'waiting for answer'.
                print("[customer] agent picked up")
                answers = {"1": "phone-800-agent-slow.wav",
                           "2": "phone-800-agent-busy.wav",
                           "3": "phone-800-agent-login.wav",
                           "4": "phone-800-agent-prices.wav"}
                st, key = play_call(src, "phone-800-agent-hello.wav", sound, allow_keys="12340")
                while True:
                    if st in ("hangup", "closed"):
                        return st != "closed"
                    if st != "key":
                        st, key = wait_key(src, 30, "12340")
                    if st in ("hangup", "closed"):
                        return st != "closed"
                    if st == "timeout" or key == "0":
                        break
                    st, key = play_call(src, answers[key], sound, allow_keys="12340")
                play_call(src, "phone-800-agent-goodbye.wav", sound)
                try: src.sendall(b"\r\nNO CARRIER\r\n")
                except OSError: return False
                print("[customer] call ended")
                return True
    return True


def pump(src, dst, watch_dial, sound, profile="generic", state=None):
    buffer = b""
    if state is None:
        state = {"dialled": False, "escaped": False}
    queued = b""
    try:
        while True:
            if queued:
                data, queued = queued, b""
            else:
                data = src.recv(4096)
            if not data:
                break
            if not watch_dial:
                # src here is the first upstream socket; the real current
                # upstream lives in state and is replaced on every dial,
                # so this direction is handled by upstream_pump instead.
                continue
            # XP -> modem direction.
            if state.get("connected"):
                # PPP traffic after CONNECT: forward every byte untouched.
                # Parsing it as AT lines corrupted frames that contained
                # CR/LF, so XP stuck on "Verifying username and password"
                # until the remote computer timed out.
                # The one exception is a real modem escape: "+++" sent on
                # its own after a pause (XP disconnecting). Without it the
                # following ATH would be forwarded as PPP data and every
                # later redial would be swallowed the same way.
                now = time.monotonic()
                last = state.get("last_xp_byte", 0)
                state["last_xp_byte"] = now
                if data.strip() == b"+++" and now - last > 0.8:
                    print("[hangup] XP escaped with +++; command mode")
                    state["connected"] = False
                    state["escaped"] = True
                    reset_line(state)
                    state["escaped"] = True
                    try:
                        src.sendall(b"\r\nOK\r\n")
                    except OSError:
                        pass
                    continue
                upstream = state.get("upstream")
                if upstream is not None:
                    upstream.sendall(data)
                continue
            buffer += data
            if b"+++" in buffer:
                state["escaped"] = True
            forward = b""
            while b"\r" in buffer or b"\n" in buffer:
                match = re.search(rb"[\r\n]", buffer)
                line = buffer[:match.start()]
                buffer = buffer[match.end():]
                stripped = line.strip()
                if not stripped:
                    continue
                dial = re.search(rb"ATD[TPW]?([+0-9*#()\- ]*)", line,
                                 re.IGNORECASE)
                if dial and not state["dialled"]:
                    state["dialled"] = True
                    state["escaped"] = False
                    raw = dial.group(1).decode("ascii", "ignore")
                    # Phone Dialer may send +1 / 001 / spaces / dashes,
                    # e.g. ATDT+1 (1234). Normalize to the phone-book
                    # number so no terminal error and the right service
                    # answers: +11234, 0011234 and 11234 all mean 1234.
                    number = re.sub(r"[^0-9*#]", "", raw)
                    if number.startswith("001") and len(number) > 3:
                        number = number[3:]
                    elif number.startswith("1") and len(number) > 1 \
                            and number[1:] in list(PHONE_BOOK) + ["5555"]:
                        number = number[1:]
                    print(f"[dial] XP is dialling {raw.strip() or '(no number)'}"
                          + (f" -> {number}" if number != raw.strip() else ""))
                    if number in ("700", "701", "800", "801", "802", "810", "811", "812", "20053"):
                        print(f"[voice] {number} -> {PHONE_BOOK[number][0]}")
                        if not voice_call(src, number, sound):
                            return
                        state["dialled"] = False
                        state["escaped"] = False
                        continue
                    if number != "5555":
                        # Talking phone book service. ATduck never sees
                        # this dial; we answer it ourselves, play dial
                        # tone + ringing + voice, then hang up cleanly
                        # so XP can dial again. Busy chance does not
                        # apply: phone services always answer.
                        import os as _os
                        name, fname = PHONE_BOOK.get(number, PHONE_UNKNOWN)
                        chosen = _os.path.join(
                            _os.path.dirname(_os.path.abspath(__file__)),
                            fname)
                        print(f"[phone] {number} -> {name}")
                        if not _os.path.isfile(chosen):
                            print(f"[phone] WARNING: {fname} missing next "
                                  f"to the proxy; hanging up")
                            state["dialled"] = False
                            try:
                                src.sendall(b"\r\nNO CARRIER\r\n")
                            except OSError:
                                pass
                            continue
                        if number not in PHONE_BOOK and sound:
                            play(chosen)
                            time.sleep(sound_duration(chosen) + 0.3)
                            bg_unknown = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "phone-bg-unknown.wav")
                            if _os.path.isfile(bg_unknown):
                                play(bg_unknown)
                                time.sleep(sound_duration(bg_unknown) + 0.3)
                            play(_here("phone-busy-tone.wav"))
                            time.sleep(2)
                            state["dialled"] = False
                            try: src.sendall(b"\r\nNO CARRIER\r\n")
                            except OSError: pass
                            continue
                        if sound:
                            threading.Thread(
                                target=lambda: play(chosen),
                                daemon=True).start()
                        wait = sound_duration(chosen)
                        print(f"[phone] playing {name} ({wait:.1f}s); "
                              f"Cancel/hang-up in XP stops it")
                        deadline = time.monotonic() + wait
                        pending = b""
                        cancelled = False
                        while time.monotonic() < deadline:
                            timeout = min(0.1,
                                          deadline - time.monotonic())
                            ready, _, _ = select.select(
                                [src], [], [], timeout)
                            if not ready:
                                continue
                            chunk = src.recv(4096)
                            if not chunk:
                                stop_sound()
                                print("[phone] XP disconnected during "
                                      "call; call ended")
                                return
                            pending += chunk
                            upper = pending.upper()
                            if b"+++" in upper or b"ATH" in upper:
                                stop_sound()
                                queued = pending
                                cancelled = True
                                print("[phone] XP hung up during call; "
                                      "sound stopped")
                                break
                        state["dialled"] = False
                        state["escaped"] = False
                        if not cancelled:
                            queued = pending
                            if sound:
                                play(_here("phone-busy-tone.wav"))
                                time.sleep(2.5)
                            try:
                                src.sendall(b"\r\nNO CARRIER\r\n")
                            except OSError:
                                pass
                            print(f"[phone] {name} finished; hung up. "
                                  f"Dial another number or 5555.")
                        continue
                    import random
                    busy_fail = bool(
                        BUSY_SOUND and BUSY_CHANCE > 0
                        and random.random() * 100 < BUSY_CHANCE)
                    if busy_fail:
                        print(f"[dial] line busy this time "
                              f"({BUSY_CHANCE}% chance)")
                    if sound:
                        cached = PREGENERATED.get((number or "5555", profile))
                        chosen = (BUSY_SOUND if busy_fail else
                                  CUSTOM_SOUND or cached
                                  or make_wav(number, profile))
                        threading.Thread(target=lambda: play(chosen),
                                         daemon=True).start()
                        if WAIT_FOR_SOUND:
                            wait = sound_duration(chosen)
                            if wait:
                                print(f"[dial] holding connection "
                                      f"{wait:.1f}s until sound finishes "
                                      f"(Cancel in XP stops it)")
                                deadline = time.monotonic() + wait
                                pending = b""
                                cancelled = False
                                while time.monotonic() < deadline:
                                    timeout = min(
                                        0.1, deadline - time.monotonic())
                                    ready, _, _ = select.select(
                                        [src], [], [], timeout)
                                    if not ready:
                                        continue
                                    chunk = src.recv(4096)
                                    if not chunk:
                                        stop_sound()
                                        print("[dial] XP disconnected "
                                              "during sound; dial dropped")
                                        return
                                    pending += chunk
                                    upper = pending.upper()
                                    if b"+++" in upper or b"ATH" in upper:
                                        stop_sound()
                                        state["dialled"] = False
                                        state["escaped"] = False
                                        queued = pending
                                        cancelled = True
                                        print("[dial] cancelled during "
                                              "sound; sound stopped, "
                                              "dial dropped")
                                        break
                                if cancelled:
                                    continue
                                queued = pending
                                if busy_fail:
                                    state["dialled"] = False
                                    state["escaped"] = False
                                    try:
                                        src.sendall(b"\r\nBUSY\r\n")
                                    except OSError:
                                        pass
                                    print("[dial] busy signal sent to "
                                          "XP; dial again to retry")
                                    threading.Thread(
                                        target=console_prompt,
                                        args=({"state": state},),
                                        daemon=True).start()
                                    continue
                    # Fresh ATduck session for every dial. Reusing the
                    # old upstream socket after a busy/connect cycle
                    # left XP stuck on "Dialing 5555" until it reported
                    # the modem/remote computer out of order, because
                    # ATduck had already ended that session.
                    try:
                        fresh = socket.create_connection(UPSTREAM, timeout=5)
                        old = state.get("upstream")
                        state["upstream"] = fresh
                        if old is not None:
                            try:
                                old.close()
                            except OSError:
                                pass
                        print("[dial] fresh modem session opened")
                    except OSError as exc:
                        print(f"[dial] cannot reach ATduck: {exc}")
                        state["dialled"] = False
                        try:
                            src.sendall(b"\r\nNO CARRIER\r\n")
                        except OSError:
                            pass
                        threading.Thread(target=console_prompt,
                                         args=({"state": state},),
                                         daemon=True).start()
                        continue
                    forward += b"ATDT" + number.encode() + b"\r"
                    continue
                if re.match(rb"AT", stripped, re.IGNORECASE):
                    # Answer modem init commands ourselves with OK.
                    # Forwarding bare AT to ATduck after a busy/connect
                    # cycle left XP repeating AT forever with no reply,
                    # so redial never started. A real modem answers OK.
                    print("[xp] " + stripped.decode("ascii", "replace")[:80]
                          + "  -> OK")
                    if re.search(rb"ATH\b|ATH0\b|ATZ\b", line,
                                 re.IGNORECASE):
                        reset_line(state)
                        old = state.get("upstream")
                        state["upstream"] = None
                        if old is not None:
                            try:
                                old.close()
                            except OSError:
                                pass
                    try:
                        src.sendall(b"\r\nOK\r\n")
                    except OSError:
                        pass
                    continue
                if state.get("dialled"):
                    forward += line + b"\r"
            if len(buffer) > 8192:
                forward += buffer
                buffer = b""
            if forward:
                target = state.get("upstream") or dst
                target.sendall(forward)
    except OSError:
        pass
    finally:
        for sock in (src, dst):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--listen-port", type=int, default=5556)
    parser.add_argument("--upstream-host", default="127.0.0.1")
    parser.add_argument("--upstream-port", type=int, default=5555)
    parser.add_argument("--no-sound", action="store_true")
    parser.add_argument("--wait-for-sound", action="store_true",
                        help="hold XP on 'Dialing' until the handshake "
                             "sound finishes, then connect")
    parser.add_argument("--sound", default=None,
                        help="play this WAV file on dial instead of the "
                             "synthesized handshake (default: "
                             "dialup-sound.wav next to this script, if present)")
    parser.add_argument("--busy-chance", type=int, default=30,
                        help="percent chance a dial fails with a busy "
                             "signal (default 30, 0 = never)")
    parser.add_argument("--profile", choices=("generic", "usr"),
                        default="generic",
                        help="handshake sound style (usr = U.S. Robotics 56K)")
    args = parser.parse_args()

    global CUSTOM_SOUND, WAIT_FOR_SOUND, BUSY_CHANCE, BUSY_SOUND, UPSTREAM
    UPSTREAM = (args.upstream_host, args.upstream_port)
    WAIT_FOR_SOUND = args.wait_for_sound
    BUSY_CHANCE = max(0, min(100, args.busy_chance))
    import os as _os
    _busy = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                          "busy-sound.wav")
    if BUSY_CHANCE > 0 and _os.path.isfile(_busy):
        BUSY_SOUND = _busy
        print(f"Busy signal ready: {BUSY_CHANCE}% of dials will fail "
              f"with a busy tone.")
    elif BUSY_CHANCE > 0:
        print("busy-sound.wav not found next to script; "
              "busy failures disabled.")
    if not args.no_sound:
        import os
        candidate = args.sound or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "dialup-sound.wav")
        if os.path.isfile(candidate):
            CUSTOM_SOUND = candidate
            print(f"Sound ready (your recording: {candidate}).")
        else:
            PREGENERATED[("5555", args.profile)] = make_wav("5555", args.profile)
            print(f"Sound ready ({args.profile} profile, number 5555).")

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", args.listen_port))
    server.listen(1)
    print("Phone book: " + ", ".join(
        f"{num} {name}" for num, (name, _f) in PHONE_BOOK.items())
        + "; 5555 dial-up internet")
    print(f"Listening on 127.0.0.1:{args.listen_port} -> "
          f"ATduck at {args.upstream_host}:{args.upstream_port}")
    print("Point VirtualBox COM1 (TCP, connect to existing socket) at "
          f"127.0.0.1:{args.listen_port}, then dial from XP. Ctrl+C to stop.")
    try:
        while True:
            client, _ = server.accept()
            try:
                upstream = socket.create_connection(
                    (args.upstream_host, args.upstream_port))
            except OSError as exc:
                print(f"Could not reach ATduck: {exc}\n"
                      "Is ATduck running? In Cygwin: "
                      "cd ~/atduck && ./atduck -l localhost:5555",
                      file=sys.stderr)
                client.close()
                continue
            print("[connect] XP connected")
            state = {"dialled": False, "escaped": False,
                     "upstream": upstream}
            threading.Thread(target=pump,
                             args=(client, upstream, True, not args.no_sound,
                                   args.profile, state),
                             daemon=True).start()
            threading.Thread(target=upstream_pump,
                             args=(state, client),
                             daemon=True).start()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
