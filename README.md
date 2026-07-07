# qrlink

Instant QR codes with scan tracking. No accounts needed.

Paste a URL → get a QR code + short link. Every scan is logged — see device types and timestamps in real-time.

## Run

```bash
uv sync
PYTHONPATH=src uv run uvicorn qrlink.main:app --reload
```

Then open http://localhost:8000
