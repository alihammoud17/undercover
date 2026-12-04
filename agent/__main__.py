"""Work the queue with the UnderCover Agent: uv run -m agent [CLM-1001] [--limit 5]"""

import argparse

from agent.claim_agent import work_claim
from agent.model import Usage
from agent.queue_agent import work_queue


def main(args: list[str] | None = None) -> None:
    """Work the claim named on the command line, or the queue up to the limit."""
    parser = argparse.ArgumentParser(prog="uv run -m agent")
    parser.add_argument("claim_id", nargs="?", help="work this one claim")
    parser.add_argument("--limit", type=int, help="work at most this many claims")
    options = parser.parse_args(args)
    if options.limit is not None and options.limit < 1:
        parser.error("--limit must be 1 or more")
    if options.claim_id:
        usage = Usage()
        print(work_claim(options.claim_id, usage=usage))
        print(usage)
    else:
        work_queue(options.limit)


if __name__ == "__main__":
    main()
