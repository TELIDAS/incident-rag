# Evaluation (test part)

Generated 2026-12-16 by `scripts/evaluate.py`. Split date X = 2021-01-01. Index: 43521 bugs. Embeddings: BAAI/bge-base-en-v1.5; reranker: Alibaba-NLP/gte-reranker-modernbert-base. ± is a 95% interval.

## duplicates, as-of (3737 queries)

| search | hit@1 | hit@5 | hit@10 |
|---|---|---|---|
| random bugs, same repo | 0.5% | **1.7%** ±0.4% | 2.7% |
| text only | 39.5% | **61.1%** ±1.6% | 69.4% |
| vector only | 50.1% | **72.2%** ±1.4% | 78.7% |
| hybrid (RRF) | 49.6% | **74.7%** ±1.4% | 81.0% |
| hybrid + rerank | 55.1% | **78.5%** ±1.3% | 84.1% |

hit@5 by group:

| group | queries | text only | vector only | hybrid (RRF) | hybrid + rerank |
|---|---|---|---|---|---|
| confirmed | 1871 | 57.0% | 68.1% | 70.1% | 74.6% |
| unconfirmed | 1866 | 65.2% | 76.4% | 79.3% | 82.5% |
| github | 3215 | 61.8% | 73.4% | 75.5% | 79.3% |
| trac | 522 | 56.7% | 64.9% | 69.5% | 73.8% |

## files, as-of (1000 queries)

| search | overlap@1 | overlap@5 | overlap@10 |
|---|---|---|---|
| random bugs, same repo | 1.3% | **8.9%** ±1.8% | 18.9% |
| text only | 25.9% | **51.7%** ±3.1% | 59.6% |
| vector only | 22.5% | **42.3%** ±3.1% | 53.1% |
| hybrid (RRF) | 25.6% | **51.1%** ±3.1% | 61.1% |
| hybrid + rerank | 25.9% | **50.9%** ±3.1% | 61.4% |

## duplicates, strict (944 queries)

| search | hit@1 | hit@5 | hit@10 |
|---|---|---|---|
| random bugs, same repo | 0.4% | **2.4%** ±1.0% | 3.6% |
| text only | 34.9% | **55.5%** ±3.2% | 63.6% |
| vector only | 46.9% | **66.3%** ±3.0% | 75.0% |
| hybrid (RRF) | 44.2% | **69.6%** ±2.9% | 76.0% |
| hybrid + rerank | 51.6% | **73.9%** ±2.8% | 80.1% |

## files, strict (1000 queries)

| search | overlap@1 | overlap@5 | overlap@10 |
|---|---|---|---|
| random bugs, same repo | 1.2% | **6.9%** ±1.6% | 16.5% |
| text only | 16.6% | **35.8%** ±3.0% | 43.1% |
| vector only | 14.7% | **29.2%** ±2.8% | 37.1% |
| hybrid (RRF) | 17.1% | **36.4%** ±3.0% | 43.8% |
| hybrid + rerank | 17.0% | **35.2%** ±3.0% | 43.5% |
