"""Checkpoint savers that misbehave on purpose."""

from langgraph.checkpoint.memory import InMemorySaver


class StoppingSaver(InMemorySaver):
    """Stops the process once, just before it saves the checkpoint of one step."""

    def __init__(self, step):
        super().__init__()
        self.stop_at = step

    def put(self, config, checkpoint, metadata, new_versions):
        if metadata.get("step") == self.stop_at:
            self.stop_at = None
            raise KeyboardInterrupt
        return super().put(config, checkpoint, metadata, new_versions)
