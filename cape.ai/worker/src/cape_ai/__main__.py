"""CLI entrypoint: python -m cape_ai [--once] [--env-file PATH]."""

from __future__ import annotations

import argparse
import logging
import sys

from .config import Settings
from .worker import Worker


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="cape.ai worker (on-demand CAPEv2 AI analysis)")
    parser.add_argument("--once", action="store_true", help="scan once and exit (no long-running loop)")
    parser.add_argument("--env-file", default=None, help="path to .env file (default: cape.ai/.env)")
    parser.add_argument("--log-level", default="INFO", help="logging level")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log = logging.getLogger("cape_ai")

    settings = Settings.load(env_file=args.env_file)
    worker = Worker(settings)
    if args.once:
        states = worker.scan_once()
        log.info("scan_once processed %s request(s)", len(states))
        for state in states:
            log.info("task=%s state=%s detail=%s", state.task_id, state.state, state.state_detail)
        return 0

    try:
        worker.run_forever()
    except KeyboardInterrupt:
        log.info("worker stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
