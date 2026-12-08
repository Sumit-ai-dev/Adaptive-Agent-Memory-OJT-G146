# AEMA Formal Specification (`SPEC.md`)

This document defines the canonical data schema, state machine, and mathematical invariants of the **Adaptive Experiential Memory Architecture (AEMA)**.

---

## 1. Experiential Memory Tuple `(c, a, p)`

Every distilled lesson stored by AEMA is represented as a structured 3-tuple:

| Field | Name | Description |
| :--- | :--- | :--- |
| `c` | **Condition / Trigger** | Semantic context or task pattern under which the lesson applies. |
| `a` | **Action / Strategy** | Affirmative operational guidance (`strategy_affirmative`) that led to success. |
| `p` | **Pitfall / Constraint** | Negative behavioral boundary (`hazard_pitfall`) distilled from failure or edge cases. |

Each record is augmented with:
- `trust_score` ($S_t \in [0.0, 1.0]$): Empirical reliability score, initialized at $S_0 = 0.50$.
- `status`: Lifecycle state (`Candidate`, `Active`, `Quarantined`, `Recovered`).
- `failure_streak` ($k \in \mathbb{Z}_{\ge 0}$): Consecutive failed executions.

---

## 2. Asymmetric Exponential Moving Average (A-EMA)

Given a scalar execution reward $R_t \in [0.0, 1.0]$ at step $t$:

$$
S_{t+1} =
\begin{cases}
\alpha S_t + (1 - \alpha) R_t & \text{if } R_t \ge 0.5 \quad (\text{Success climb, } \alpha = 0.85) \\
\beta S_t + (1 - \beta) R_t & \text{if } R_t < 0.5 \quad (\text{Failure penalty, } \beta = 0.70)
\end{cases}
$$

- **Asymmetry invariant ($\beta < \alpha$):** Confidence is earned slowly ($\alpha = 0.85$, weight $0.15$ on new success) and lost rapidly ($\beta = 0.70$, weight $0.30$ on new failure).

---

## 3. Lifecycle State Machine & Theorem 1 Quarantine

```text
  [Candidate] --(R_t >= 0.5)--> [Active]
       |                            |
       | (k >= k*)                  | (k >= k* or S_t < tau_q)
       v                            v
  [Quarantined] <--(fails)-- [Recovered]
       |
       +--(manual / re-eval R_t >= 0.5)--> [Recovered]
```

- **Theorem 1 (Deterministic Quarantine Bound):** For any memory starting at $S_0 = 0.50$ with quarantine threshold $\tau_q = 0.25$ and failure penalty $\beta = 0.70$, repeated failures ($R_t = 0.0$) guarantee $S_k < \tau_q$ in at most:
  $$k^* = \left\lceil \frac{\ln(\tau_q / S_0)}{\ln(\beta)} \right\rceil = \left\lceil \frac{\ln(0.5)}{\ln(0.70)} \right\rceil = 2 \text{ to } 3 \text{ consecutive failures } (k^* \le 3)$$
- **Isolation invariant:** `Quarantined` memories are never deleted (preserving auditability) and are excluded from affirmative prompt injection.
