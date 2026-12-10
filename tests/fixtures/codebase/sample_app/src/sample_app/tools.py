"""Tools the agent may call."""

from langchain_core.tools import tool

from sample_app.utils import normalize


@tool
def lookup_order(order_id: str) -> str:
    """Look up an order by ID."""
    return f"Order {normalize(order_id)} is shipped"
