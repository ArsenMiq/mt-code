# Architecture

The HTTP API hands each chat message to the support agent. The agent retrieves
policy passages and calls the order lookup tool when the message mentions an order.
