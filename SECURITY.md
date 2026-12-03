# Security and privacy
- The bot token, chat id, balance and signal journal stay on your computer in git-ignored files; the config is readable only by your account.
- The bot polls Telegram; no port is opened. It answers one paired private chat and cannot place orders.
- Messages (including your balance when shown) pass through Telegram and are not end-to-end encrypted.
- Market data requests carry no account details. Price, yield, positioning, calendar and news providers see your IP address.
- Error output has tokens redacted.
- After cloning, enable the commit guard: `git config core.hooksPath .githooks`. Put names, emails or ids to block in `.private-terms`, one per line.
- If a token leaks: @BotFather `/revoke`, then `./gbpusd bot-setup`.
