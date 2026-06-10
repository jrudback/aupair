# Au Pair Hours Scheduler

## Running locally

```bash
python3 server.py
```

The server prints two links on startup — one for the family, one for the au pair. Tokens are generated once and saved in `config.json`.

## Making it accessible over the web

**Option A — ngrok (quick, free)**
```bash
# Install: https://ngrok.com/download
ngrok http 8080
# Copy the https://xxxx.ngrok.io URL — append ?token=... for each person
```

**Option B — run on a VPS / Raspberry Pi**
```bash
# On your server:
git clone / scp the aupair folder
python3 server.py &
# Open port 8080 in your firewall
# Access via http://YOUR_IP:8080/?token=...
```

**Option C — Railway / Render (free hosting)**
- Push to GitHub, connect to Railway.app or Render.com
- Set start command: `python3 server.py`
- Set `PORT` env var if needed (the app reads it automatically)

## Payment rules

- Base: 6 000 SEK/month covers 25h/week
- Extra weekday hours (06:00–22:00): **60 SEK/h**
- Extra weekend/holiday hours (06:00–22:00): **80 SEK/h**
- Hours 22:00–06:00: **50% of applicable rate** (30 or 40 SEK/h)
- Swedish public holidays 2024–2027 are built in

## Links

After running the server, share:
- **Family link**: `http://YOUR_HOST:8080/?token=FAMILY_TOKEN`
- **Au pair link**: `http://YOUR_HOST:8080/?token=AUPAIR_TOKEN`

Tokens are in `config.json`. Keep the family token private — it allows editing the schedule.
