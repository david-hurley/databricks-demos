# [06] Verify approximate facts and extend rule coverage

**Status:** todo

## Goal
Every fact and threshold in the rules is sourced, and the common misses from ticket 03 are rules.

## Context
Verified from release notes: component versions for 11.3–17.3 LTS. Approximate: 10.4 LTS
(archived notes) and the first Python 3.12 wheels for pandas (2.1.1), PyArrow (14.0),
SciPy (1.11.2) and matplotlib (3.8). These are marked `medium` confidence in `PIN_RULES`.

## Tasks
- [ ] Confirm the Python 3.12 wheel thresholds on PyPI and the 10.4 LTS versions
- [ ] Add ML runtime library versions for the LTS releases the customer uses
- [ ] Candidates: pandas `numeric_only` reductions, implicit coercion on INSERT, Delta protocol
      features, egg support boundary, no-isolation access mode availability on 17.3
- [ ] Add a rule per confirmed miss from the customer run
- [x] Java 8 → 17 and library-build rules for 14.3 → 16.4 (2026-12-01): SPK008, CMP012–CMP015,
      LIB006–LIB010, and a Java 17 variant of LIB003; validation job `legacy_jvm_cluster`
- [ ] Pins that downgrade libraries the target already ships (needs per-runtime package lists)
- [ ] Java 17 checks inside init scripts (JVM flags, `python3.x` paths are already covered)
- [ ] Confirm the removed-JVM-option list (`_REMOVED_JVM_FLAGS`) against JDK 17 behavior

## Notes
