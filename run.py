import os
import sys
import time
import signal
import logging
import argparse
import threading
import subprocess
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler("voice_bot.log")],
)
log = logging.getLogger(__name__)

SERVER_PORT = 8080


def start_uvicorn():
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "webhook_server:app",
         "--host", "0.0.0.0", "--port", str(SERVER_PORT),
         "--log-level", "warning"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    log.info(f"Webhook server started (PID {proc.pid}) on port {SERVER_PORT}")
    time.sleep(2)
    return proc


def main():
    p = argparse.ArgumentParser(description="Voice Bot launcher")
    p.add_argument("--scenarios", nargs="+")
    p.add_argument("--count", type=int)
    p.add_argument("--delay", type=int, default=35)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--report", action="store_true")
    p.add_argument("--no-tunnel", action="store_true")
    args = p.parse_args()

    server_proc = None
    try:
        if args.dry_run:
            subprocess.run([sys.executable, "bot.py", "--dry-run"])
            return

        if args.report:
            subprocess.run([sys.executable, "bot.py", "--report"])
            return

        server_proc = start_uvicorn()

        if not args.no_tunnel:
            from utils.tunnel import start_tunnel
            public_url = start_tunnel(port=SERVER_PORT)
            log.info(f"Public URL: {public_url}")
        else:
            public_url = os.environ.get("WS_PUBLIC_URL", "")
            if not public_url:
                log.error("--no-tunnel used but WS_PUBLIC_URL not set")
                sys.exit(1)

        os.environ["WS_PUBLIC_URL"] = public_url

        bot_args = [sys.executable, "bot.py"]
        if args.scenarios:
            bot_args += ["--scenarios"] + args.scenarios
        if args.count:
            bot_args += ["--count", str(args.count)]
        bot_args += ["--delay", str(args.delay)]

        log.info(f"Launching bot: {' '.join(bot_args)}")
        subprocess.run(bot_args)

    except KeyboardInterrupt:
        log.info("Interrupted")
    finally:
        if server_proc:
            server_proc.terminate()
            log.info("Webhook server stopped")
        if not args.no_tunnel:
            try:
                from utils.tunnel import stop_tunnel
                stop_tunnel()
            except Exception:
                pass


if __name__ == "__main__":
    main()
