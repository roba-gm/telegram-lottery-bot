# Telegram LotteryBot

A single-admin Telegram bot for running ticket-based lotteries with deterministic ticket state transitions (`AVAILABLE -> PENDING_REVIEW -> SOLD`), buyer payment screenshot verification, manual offline bookings, winner recording, and post-draw non-winner privacy cleanup.

## Architecture

```text
telegram-lottery-bot/
├── main.py                        # CLI launcher
├── pyproject.toml                 # Pytest configuration
├── requirements.txt               # Dependencies
├── .env.example                   # Environment template
└── src/lottery_bot/
    ├── config.py                  # Environment settings loader
    ├── models.py                  # Domain models & lifecycle enums
    ├── validators.py              # Field & ticket input validation
    ├── db.py                      # SQLite atomic state machine & cleanup
    ├── formatting.py              # Shared buyer/admin message formatters
    ├── keyboards.py               # Paginated ticket grid & admin inline menus
    ├── buyer_handlers.py          # /start, /tickets, /my, checkout flow
    ├── admin_handlers.py          # /admin, lottery wizard, approve/reject, offline booking, draw, purge
    └── bot.py                     # Application wiring & lock-expiry job
```

## Setup

1. **Create a bot token** via [@BotFather](https://t.me/BotFather) (`/newbot`) and get your numeric Telegram user ID (e.g. via [@userinfobot](https://t.me/userinfobot)).
2. **Create and activate a virtual environment**:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```
3. **Install dependencies**:
   ```powershell
   pip install -r requirements.txt
   ```
4. **Configure `.env`**:
   ```powershell
   Copy-Item .env.example .env
   ```
   Set `TELEGRAM_BOT_TOKEN` and `ADMIN_USER_ID` in `.env`.
5. **Run the bot**:
   ```powershell
   python main.py
   ```

## Core Features Implemented

- **Deterministic Ticket Pool (`SQLite BEGIN IMMEDIATE`)**: Prevents double-selling across simultaneous buyer requests and admin manual bookings.
- **Buyer Flow (`/start`, `/tickets`, `/my`)**: Displays active lottery banner, prizes, payment account, paginated 5×5 ticket grid with live selection & dynamic total (`Price × Qty`), and step-by-step validated checkout (Name, Address, Phone, Sender Account, Photo Screenshot).
- **Admin Flow (`/admin`)**: Strictly gated to `ADMIN_USER_ID`:
  - **Lottery Creation Wizard**: Title, banner photo, ticket count, price, payment account, announcement, and prize tiers.
  - **Inline Approval Queue**: Receive payment screenshots with `[Approve]` / `[Reject]` buttons and preset or custom rejection reasons.
  - **Manual Offline Booking**: Reserve and assign tickets directly for offline buyers (`booking_source=ADMIN`).
  - **Broadcast Announcements**: Message all registered users or confirmed ticket holders.
  - **Lifecycle Controls**: Open drafts, close sales early for draw, or cancel lottery.
  - **Draw & Winner-Only Data Cleanup**: Assign winning ticket IDs to prize tiers, export CSV snapshot, and run two-step confirmed purge that retains winner records & `AuditSummary` while wiping non-winner personal data.

## Tests

```powershell
pytest
```
