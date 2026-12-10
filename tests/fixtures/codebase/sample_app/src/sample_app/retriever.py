"""Policy document retrieval."""

POLICIES = [
    "Refunds are accepted within 30 days.",
    "Orders ship within two business days.",
]


class PolicyRetriever:
    def search(self, query: str, k: int = 2) -> list[str]:
        """Naive similarity_search over the policy list."""
        words = set(query.split())
        scored = sorted(POLICIES, key=lambda p: -len(words & set(p.lower().split())))
        return scored[:k]
