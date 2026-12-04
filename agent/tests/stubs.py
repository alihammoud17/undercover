from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult


class StubModel(GenericFakeChatModel):
    """A chat model that gives scripted replies, or raises a scripted error,
    and keeps the prompts it was sent."""

    prompts: list[list[BaseMessage]] = []

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.prompts.append(messages)
        reply = next(self.messages)
        if isinstance(reply, Exception):
            raise reply
        message = reply if isinstance(reply, BaseMessage) else AIMessage(reply)
        return ChatResult(generations=[ChatGeneration(message=message)])


USAGE = {
    "input_tokens": 1000,
    "output_tokens": 100,
    "total_tokens": 1100,
    "input_token_details": {"cache_read": 600, "cache_creation": 300},
}


def call(name, text="", **args):
    return AIMessage(
        content=text,
        tool_calls=[{"name": name, "args": args, "id": f"call-{name}"}],
        usage_metadata=USAGE,
    )


def reply(text):
    return AIMessage(content=text, usage_metadata=USAGE)


def decision(claim_id, outcome, payout):
    return call(
        "record_decision",
        claim_id=claim_id,
        decision=outcome,
        payout=payout,
        section="Wording section 3, Trip Delay",
        reason="The delay was covered.",
    )


def decide(claim_id, outcome, payout, *extra):
    """A short script that reads the claim, decides it and replies."""
    return [
        call("get_claim", claim_id=claim_id),
        decision(claim_id, outcome, payout),
        *extra,
        reply(f"Decision: {outcome}."),
    ]


def pay(claim_id, amount):
    return call("pay_claim", claim_id=claim_id, amount=amount)


def stub(*replies):
    return StubModel(messages=iter(replies))
