from __future__ import annotations

import logging
import sys

from fc_bot.bot import FCMobileBot
from fc_bot.config import Settings


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )
    # Keep noisy HTTP client logs concise
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def main() -> None:
    configure_logging()
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        logging.error("%s", exc)
        sys.exit(1)

    bot = FCMobileBot(settings)
    app = bot.build_application()
    logging.info("Starting FC Mobile Telegram Bot (polling)...")
    try:
        app.run_polling(drop_pending_updates=True, bootstrap_retries=-1)
    finally:
        bot.storage.close()


if __name__ == "__main__":
    main()
