"""What the agent prints, from the command line and from its service."""

import logging
import sys


def log_to_console() -> None:
    """Print the agent's report lines and summaries."""
    logging.basicConfig(format="%(message)s", stream=sys.stdout)
    logging.getLogger("agent").setLevel(logging.INFO)
