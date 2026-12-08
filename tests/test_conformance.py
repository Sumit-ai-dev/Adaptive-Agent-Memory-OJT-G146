import json
from pathlib import Path

VECTORS_PATH = Path(__file__).resolve().parent.parent / "conformance" / "aema_vectors.json"


def _aema_step(s_t: float, reward: float, alpha: float, beta: float) -> float:
    if reward >= 0.5:
        return alpha * s_t + (1.0 - alpha) * reward
    return beta * s_t + (1.0 - beta) * reward


def test_conformance_vectors() -> None:
    data = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))
    c = data["constants"]
    alpha = c["alpha"]
    beta = c["beta"]
    theta = c["quarantine_threshold"]

    for case in data["trust_updates"]:
        if "rewards" in case:
            s = case["s_t"]
            for r in case["rewards"]:
                s = _aema_step(s, r, alpha, beta)
            assert abs(s - case["expected_final_s"]) < 1e-4, case["name"]
            status = "quarantined" if s < theta else "active"
            assert status == case["expected_status"], case["name"]
        else:
            s_next = _aema_step(case["s_t"], case["reward"], alpha, beta)
            assert abs(s_next - case["expected_s_next"]) < 1e-4, case["name"]
            status = "quarantined" if s_next < theta else "active"
            assert status == case["expected_status"], case["name"]
