"""HTTP routes for the chat assistant."""

from fastapi import FastAPI

from sample_app.agent import SupportAgent

app = FastAPI()
agent = SupportAgent()


def create_app() -> FastAPI:
    return app


@app.post("/chat")
async def chat(message: str) -> dict:
    """Answer one customer message."""
    reply = agent.answer(message)
    return {"reply": reply}
