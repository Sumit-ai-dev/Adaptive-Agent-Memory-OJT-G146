from locust import HttpUser, between, task


class AemaAgentUser(HttpUser):
    """Simulates concurrent AI agents querying AEMA health and memory endpoints."""

    wait_time = between(0.5, 2.0)

    @task(3)
    def health_check(self) -> None:
        self.client.get("/api/health", name="/api/health")

    @task(1)
    def list_memories(self) -> None:
        self.client.get("/api/v1/memories", name="/api/v1/memories")
