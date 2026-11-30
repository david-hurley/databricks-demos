# [05] Validate and tune the optional LLM review

**Status:** todo

## Goal
Know whether the customer's workspace can serve the review, what it adds over the rules, and
what it costs per job.

## Context
`llm.py` calls `/serving-endpoints/<name>/invocations` with a chat payload and no temperature
(some Claude endpoints reject it). Each job's code plus the rule findings go in one request,
capped at 150k characters.

## Tasks
- [ ] Confirm a suitable serving endpoint exists in the customer's workspace and region
- [ ] Compare LLM findings against seeded issues (ticket 02): precision, misses
- [ ] Measure tokens and latency per job; decide on a per-run budget
- [ ] Confirm with the customer that sending code to the in-workspace endpoint is acceptable

## Notes
