"""The support agent: retrieves policy context and calls tools."""

from sample_app.retriever import PolicyRetriever
from sample_app.tools import lookup_order
from sample_app.utils import normalize


class SupportAgent:
    def __init__(self) -> None:
        self.retriever = PolicyRetriever()

    def answer(self, message: str) -> str:
        text = normalize(message)
        context = self.retriever.search(text)
        if "order" in text:
            return lookup_order(text)
        return build_prompt(text, context)


def build_prompt(message: str, context: list[str]) -> str:
    joined = "\n".join(context)
    return f"Context:\n{joined}\n\nUser: {message}"
