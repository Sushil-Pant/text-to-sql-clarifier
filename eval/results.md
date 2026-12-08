# Benchmark Results

Run at 2026-12-07T18:29:59 by `eval/benchmark.py`.

| Metric | Result | How it is measured |
|---|---|---|
| SQL Execution Accuracy | 100.0% (10/10) | Unambiguous scored cases whose result matches the reference SQL |
| Ambiguity Detection Accuracy | 85.0% (17/20) | First-turn classification on scored cases: ambiguous flagged, unambiguous not flagged |
| Average Response Time | 8421 ms (median 1977 ms) | Mean first-turn `engine.step()` latency, LLM calls included, scored cases only |
| Overall Query Success Rate | 85.0% (17/20) | Correct unambiguous answers plus correctly flagged ambiguous questions, scored cases only |
| API failures (excluded above) | 0 | Requests the provider rejected after all retries |
| Test Cases Run | 20 (10 unambiguous, 10 ambiguous scored) | Entries in `eval/test_cases.json` |

## Per-case results

| ID | Type | First turn | Detected | Executed correctly | Time (ms) | SQL attempts | API error | Question |
|---|---|---|---|---|---|---|---|---|
| C01 | clear | result | yes | yes | 17407 | 1 | no | How many customers are in the database? |
| C02 | clear | result | yes | yes | 1433 | 1 | no | How many customers are from Nepal? |
| C03 | clear | result | yes | yes | 1453 | 1 | no | How many customers are inactive? |
| C04 | clear | result | yes | yes | 1970 | 1 | no | How many products are in the Electronics category? |
| C05 | clear | result | yes | yes | 10453 | 1 | no | What are the 5 most expensive products by list price? Show the name and list price. |
| C06 | clear | result | yes | yes | 5440 | 1 | no | How many orders have the status refunded? |
| C07 | clear | result | yes | yes | 1450 | 1 | no | What is our total net revenue from completed orders, after discounts? |
| C08 | clear | result | yes | yes | 8313 | 1 | no | How many orders were placed on or after 2026-11-01? |
| C09 | clear | result | yes | yes | 1866 | 1 | no | How many payments have the status succeeded? |
| C10 | clear | result | yes | yes | 11068 | 1 | no | What is the average gross_amount of orders with the status shipped? |
| A01 | ambiguous | clarify | yes | n/a | 46374 | 0 | no | Show me our top customers |
| A02 | ambiguous | result | no | n/a | 1591 | 1 | no | What was our revenue last month? |
| A03 | ambiguous | clarify | yes | n/a | 2959 | 0 | no | Which products sell the best? |
| A04 | ambiguous | clarify | yes | n/a | 5747 | 0 | no | How much did we make last quarter? |
| A05 | ambiguous | clarify | yes | n/a | 41903 | 0 | no | What's the average order value? |
| A06 | ambiguous | result | no | n/a | 1783 | 1 | no | Show me the most recent orders |
| A07 | ambiguous | clarify | yes | n/a | 1935 | 0 | no | How many orders shipped last week? |
| A08 | ambiguous | clarify | yes | n/a | 1756 | 0 | no | Who are our most active customers? |
| A09 | ambiguous | result | no | n/a | 1984 | 1 | no | Total sales by country for last year |
| A10 | ambiguous | clarify | yes | n/a | 1530 | 0 | no | What's our best performing product category? |
