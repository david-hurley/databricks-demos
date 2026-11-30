# [04] Analyze tasks whose code lives in Git

**Status:** todo

## Goal
Tasks with a `git_source` are analyzed instead of listed as "not analyzed".

## Context
The workspace export API can't read a job's Git source. Options: read from an existing Git
folder the customer already has checked out, accept a local checkout path in the CLI, or
clone into a temporary Git folder (a workspace write, so it needs the customer's sign-off).

## Tasks
- [ ] Pick an approach with the customer
- [ ] Map relative task paths to files in the checkout
- [ ] Tests with a fake checkout

## Notes
