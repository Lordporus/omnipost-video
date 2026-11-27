# OmniPost Video

Self-hosted, zero-API-fee Python video syndication engine built on the OmniPost CDP core. Automatically ingests videos from a watched local folder or Google Drive, attaches captions, hashtags, and custom CTAs, and publishes 3x/day across 6 platforms with crash-safe tracking.

## Supported Platforms (Zero Recurring API Fees)
- **X (Twitter)** — Stealth Chrome CDP
- **Meta Threads** — Stealth Chrome CDP
- **Instagram** — Stealth Chrome CDP
- **YouTube Studio** — Stealth Chrome CDP
- **Facebook** — Stealth Chrome CDP
- **Dailymotion** — Official Free Dailymotion API

## Key Features
- **Dual Video Source Watcher:** Picks up new `.mp4` files from a local folder or Google Drive.
- **Smart Metadata & CTA:** Uses sidecar `.txt`/`.json` metadata when present, or auto-generates title/hashtags via LLM, appending your configured CTA.
- **3x/Day Scheduler with Jitter:** Publishes on configurable daily slots with randomized jitter.
- **Crash-Safe Ledger (`state.json`):** Tracks per-video, per-platform status to prevent duplicate posts; retries failed platforms up to 3 times before skipping and archiving.
- **Telegram Alerts:** Sends real-time run summaries (success/failure breakdown per platform).
- **Docker + noVNC Ready:** One-time browser login on Linux VPS without sharing account credentials.
- **Optional Add-on Toggle:** Config flag to enable OmniPost AI text + image rotation across X, Threads, LinkedIn, and Bluesky.
