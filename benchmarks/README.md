# AEMA Empirical Benchmark Suite

This directory contains the reproducible empirical evaluation harnesses, datasets, manifests, evaluators, and results for the **Adaptive Experience Memory Agent (AEMA)** research project.

---

## 🎯 Benchmark Objectives

Standard LLM benchmarks evaluate single-turn model capability (Pass@1). However, evaluating autonomous agent memory requires measuring:
1. **Continuous Experiential Adaptation**: Can the agent learn from feedback across sequential trials without model fine-tuning?
2. **Negative Transfer Quarantine**: Does the agent avoid repeating obsolete or toxic advice when prior experiences conflict with updated ground truth?
3. **The Zero-Tax Property**: Does the quarantine mechanism leave benign retrieval recall unpenalized?

---

## 📊 Benchmark Portfolio

The AEMA suite evaluates memory across 5 distinct ablation conditions:
* `vanilla`: Zero memory control (stateless agent).
* `naive_rag`: Standard top-$k$ cosine similarity retrieval.
* `recency`: Exponential temporal decay on memory age.
* `symmetric`: Symmetric exponential moving average ($\alpha = \beta = 0.50$).
* `adaptive`: Full AEMA architecture (Asymmetric EMA with Theorem 1 quarantine threshold $\theta = 0.35$).

### 1. MemoryAgentBench (2024 SOTA Agent Memory Benchmark)
Evaluates 4 core competencies across 500 evaluations per model:
* **Conflict Resolution (CR — 125 evals)**: Tests whether the agent can isolate obsolete memories when facts change over time.
* **Accurate Retrieval (AR — 125 evals)**: Tests precise factual needle retrieval in dense distractor contexts (`ruler_qa1_197K`).
* **Long-Range Understanding (LRU — 125 evals)**: Multi-chapter narrative reasoning across ~5,000-token novel sequences.
* **Test-Time Learning (TTL — 125 evals)**: Sequential few-shot in-context adaptation from 50 demonstrations.

**Key Empirical Results**:
* On **`qwen2.5:14b`**: AEMA achieved **96.0% accuracy (24/25)** on Conflict Resolution with **0.9600 Token F1** vs 48.0% for Naive RAG (**2.0x Baseline Win**).
* On **`deepseek-r1:8b`**: AEMA achieved **72.0% accuracy (18/25)** vs 24.0% for symmetric RAG (**3.0x Baseline Win**), proving AEMA prevents reasoning models from falling into cognitive rationalization loops.
* On **`gemma2:9b`**: AEMA achieved **100.0% (25/25 perfect score)**.
* On **Accurate Retrieval**: AEMA achieved **100% parity (72.0% on Qwen 14B, 60.0% on LLaMA 8B)** with the fastest latency, verifying the **Zero-Tax Principle**.

### 2. Python SWE API Evolution Suite
Evaluates agent resilience against real-world library deprecations and breaking changes:
* Real programmatic execution using `pytest` in isolated temporary directories.
* Evaluates multi-trial self-healing up to `max_trials: 3`.
* Measures **Recovery Rate (RR)** and **Error Recurrence Rate (ERR)**.

**Key Empirical Results (`qwen2.5-coder:7b`)**:
* **Naive Vector RAG**: 0.0% Recovery Rate, 100.0% Error Recurrence Rate (repeats identical compiler errors across all trials).
* **AEMA v2**: **100.0% Recovery Rate**, **0.0% Error Recurrence Rate**, **100.0% Pass@3** (failure feedback decays trust below 0.35, quarantines the bad snippet, and injects pitfall avoidance warnings).

### 3. ToolBench Adversarial Traps (ICLR 2024)
Evaluates parameter drift and deprecated schema traps across 100 tool inferences.
* AEMA achieved 100% Pass@1 while reducing token overhead by **9.0%** (2,433 vs 2,673 tokens) via compact 3-tuple distillation.

---

## 🚀 How to Reproduce Locally ($0.00 Cloud Cost)

All benchmarks can be executed on consumer hardware (e.g. NVIDIA RTX 3060 12GB or CPU) using Ollama with zero external API keys:

### 1. Prerequisites
```bash
# Pull required open-weights models
ollama pull qwen2.5:14b
ollama pull llama3.1:8b
ollama pull deepseek-r1:8b
ollama pull qwen2.5-coder:7b
```

### 2. Run MemoryAgentBench
```bash
# Run all 4 competencies across all 5 conditions on Qwen 2.5 14B (8k context)
python benchmarks/memoryagentbench_runner.py --model qwen2.5:14b --num-ctx 8192

# Run on LLaMA 3.1 8B
python benchmarks/memoryagentbench_runner.py --model llama3.1:8b

# Run on DeepSeek R1 8B
python benchmarks/memoryagentbench_runner.py --model deepseek-r1:8b --num-ctx 16384
```

### 3. Run Python SWE API Evolution Suite
```bash
# Run multi-trial self-healing benchmark with real pytest subprocesses
python benchmarks/python_api_runner.py --model qwen2.5-coder:7b --max-trials 3
```

### 4. Run ToolBench Traps
```bash
python benchmarks/run_free_gpu_benchmark.py --benchmark toolbench --trials 4
```

---

## 📁 Results Directory Layout

Telemetry traces and metric summaries are exported to `benchmarks/results/`:
```text
benchmarks/results/
├── memoryagentbench/
│   ├── summary_pilot_ollama_20261127_102846.csv  # LLaMA 3.1 8B 500-eval master summary
│   ├── summary_pilot_ollama_20261127_140632.csv  # Qwen 2.5 14B 500-eval master summary
│   └── adaptive/                                 # Condition-specific JSONL trial logs
├── python_api_evolution/                         # Pytest multi-trial telemetry
└── AEMA_V1_PILOT_BENCHMARK_REPORT.md            # Historical pilot comparisons
```
