# Dial-Up Simulation 📞💾

A working dial-up internet simulation for **Windows XP in VirtualBox** — with real modem sounds, a fake phone network, and a full fake ISP customer service center.

Dial **5555** in XP, hear the dial tone and modem handshake, and XP actually connects to the internet through the simulated modem. Or dial the phone book numbers in HyperTerminal and talk to **Balkan Online Customer Service** in English or Bulgarian.

This is my first project like this. I hope you like it! — Tanyu Rusev

---

## 📖 Phone Book

| Number | Service |
|---|---|
| **5555** | Dial-up internet (Balkan Online ISP) |
| **800** | Balkan Online Customer Service — English |
| **801** | FAQ direct — English |
| **802** | Live agent direct — English |
| **810** | Balkan Online Customer Service — Bulgarian |
| **811** | FAQ direct — Bulgarian |
| **812** | Live agent direct — Bulgarian |
| **700** | Answering machine — leave a message (30 seconds) |
| **701** | Answering machine — play last message |
| **1234** | Sound Test Service |
| **100** | Speaking Clock |
| **300** | Joke Line |
| **500** | Modem Song line |
| **20053** | Greeting in my own voice |

> ⚠️ Please do **not** dial **200 (Weather)** and **400 (Haskovo News)** — those are personal and not for use. Only dial the numbers in this phone book.

### Balkan Online Customer Service features
- Press **1** Requesting Help (1 Internet, 2 Phone Line, 3 Modem, 4 Dial-Up Plan, 5 Account Limit), **2** FAQ, **3** repeat menu, **0** end call
- After the automatic answer, press **1** again to queue for a **live agent**
- Queue with hold music + UK dial tone + please-wait voice
- **10 random live agents** per language, with matching male/female voices
- **Typed chat** with the agent in HyperTerminal — type `internet is slow`, `busy signal`, `password`, `price plan`, `hello`, `bye` (Bulgarian words in Latin letters work too: `baven`, `zaeto`, `parola`, `cena`)
- Press **5 / 6** in the agent menu to transfer to a Bulgarian / English Internet Specialist (transfer voice + 10 seconds waiting tone)
- Live agents work **Monday–Friday 09:00–18:00 on your host PC clock** (in Bulgaria that is Bulgarian time; in the USA it is your local US time — no timezone conversion needed) — outside working hours you get voicemail + "number not available"
- Random realism: **30% busy line** when dialing internet, **20% line drop** 15–30 minutes after connecting

---

## 🛠️ Requirements

- VirtualBox with Windows XP
- Python on the host PC
- Cygwin on the host PC (for ATduck + slirp)

## 🚀 Setup

> ⚠️ **WARNING: Install Cygwin FIRST and build the slirp file BEFORE starting the modem (`start-modem.bat`). If Cygwin/slirp is missing, the modem will FAIL to start and XP will not connect.** Follow Step 1 first, then continue in order.

### Step 1 — Install Cygwin, get ATduck, build slirp
ATduck is written in **Perl**, so Perl is required — it is not optional.
1. Install Cygwin (keep the default `C:\cygwin` or `C:\cygwin64` folder) with these packages: `perl`, `perl-IO-Tty`, `git`, `gcc-core`, `make`, `patch`, `wget`
2. Open the Cygwin terminal and clone ATduck into your Cygwin home folder (the batch file expects it at `~/atduck`):
   ```
   cd ~
   git clone https://github.com/nandhp/atduck
   cd atduck
   ```
3. Build slirp 1.0.17 with ATduck's patches (see the `slirp` folder / README inside the ATduck repo). The finished file must end up named **`slirp-nandhp-patch.exe`** inside `~/atduck`, next to the `atduck` script — that exact name and place is what ATduck looks for when XP dials 5555. Verify before continuing:
   ```
   ls -l ~/atduck/slirp-nandhp-patch.exe
   ```
   This build is the fiddly part on modern Cygwin (old code: prototype generation, `-fgnu89-inline`, `-fcommon`, and a missing `-lcrypt` may all need attention). If you get errors, try to fix them first (usually a missing package from step 1); if it still doesn't work, contact me on Discord (below) and I'll help you with the solution.

### Step 2 — Start everything with one batch file
Do **not** start ATduck by hand. Run **`start-modem.bat`** on the host: it finds Cygwin, starts ATduck on `127.0.0.1:5555`, then starts the Python dial-tone proxy on port **5556** — the proxy plays the dial tone/handshake sounds and answers all the phone book numbers. Leave both windows open while you use XP. (Python must be installed on the host and on PATH.)

### Step 3 — Create the modem in Windows XP
1. Shut down XP. VirtualBox Settings → Serial Ports → enable **COM1**, Port Mode: **TCP**, connect to `127.0.0.1:5556`
2. Boot XP → Control Panel → Phone and Modem Options → Modems → Add → "Don't detect my modem; I will select it from a list" → **Standard 56000 bps Modem** → **COM1**
3. Modem Properties → Maximum Port Speed: **115200**

### Step 4 — Create the dial-up connection in XP
1. Control Panel → Network Connections → Create a new connection
2. "Connect to the Internet" → "Set up my connection manually" → "Connect using a dial-up modem"
3. ISP name: **Balkan Online**, phone number: **5555**
4. Username/password: anything works (for example `user` / `user`)
5. Press **Dial** — hear the handshake, XP verifies username/password, and you're online!

Plain HTTP websites load in Internet Explorer. Modern HTTPS sites will fail — that's normal for old browsers.

### Step 5 — Try the phone book
Open HyperTerminal in XP (Start → All Programs → Accessories → Communications), connect to COM1, type `ATDT800` and press Enter. Use keyboard numbers for menus, type questions to the live agent.

> ℹ️ XP Phone Dialer's keypad does **not** send digits — use **HyperTerminal** for the menus.

---

## 🔧 Troubleshooting

**Errors building slirp in Cygwin**
Usually a missing package. Re-run the Cygwin installer and add `perl`, `perl-IO-Tty`, `git`, `gcc-core`, `make`, `patch`, `wget`, then build again. Check the finished file is named `slirp-nandhp-patch.exe` inside `~/atduck`. Read the exact error lines — they name the missing file/package. If you still can't fix it, contact me on Discord (below) and I'll help you with the solution.

**XP stuck on "Dialing 5555"**
The proxy window must be running (`start-modem.bat`) and ATduck must be running in Cygwin. Check VirtualBox COM1 points to `127.0.0.1:5556`.

**Stuck on "Verifying username and password"**
ATduck/slirp is not answering. Restart ATduck in Cygwin, then redial. Any username/password works — it's never the password.

**Busy signal when dialing 5555**
That's a feature! 30% of dials get a busy line, like the real 90s. Just redial.

**Connection drops after 15–30 minutes**
Also a feature — 20% random line drop. Redial to reconnect.

**Websites don't open / "no internet" in old apps**
Plain HTTP sites work; HTTPS/TLS fails in old browsers and apps. That's expected. `ping` timing out is also normal — slirp does not forward ICMP.

**Keypad doesn't work in Phone Dialer**
Known XP limitation. Use HyperTerminal and type the digits there.

**Live agent says out of working hours**
Agents work Monday–Friday 09:00–18:00 based on your **host PC clock** — your local time wherever you are, no timezone conversion. Check your PC time and day are correct, or record on a weekday between 9 AM and 6 PM your time.

**No sound**
Sounds play through the **host PC speakers**, not inside XP. Check host volume.

---

## 💬 Contact

Questions or problems? Message me on Discord: **taniorusevofficial2008**

Thanks for using my project, Dial-Up Simulation. This is my first time, so I hope you like it! ❤️
