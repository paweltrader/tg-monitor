"""Entry point for the background collector.

    python run_collector.py

Requires a Telegram session (run `python -m tg_monitor.login` first) and a populated .env.
"""

from tg_monitor.collector import main

if __name__ == "__main__":
    main()
