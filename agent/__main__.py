"""Work the queue with the UnderCover Agent: uv run -m agent [CLM-1001]"""

import sys

from agent.claim_agent import work_claim
from agent.model import Usage
from agent.tools import call_backend


def main(args: list[str]) -> None:
    """Work the claim named on the command line, or every waiting claim."""
    usage = Usage()
    claim_ids = args or [
        c["claim_id"]
        for c in call_backend("GET", "/api/claims")
        if c["status"] == "waiting"
    ]
    for claim_id in claim_ids:
        print(work_claim(claim_id, usage=usage), flush=True)
    print(usage)


if __name__ == "__main__":
    main(sys.argv[1:])
