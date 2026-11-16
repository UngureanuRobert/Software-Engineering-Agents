# ADR-011: Deliver a branch and a PR draft; never merge

**Status:** accepted

## Decision
Delivery writes one squashed commit on `engineering-agents/<task>` in the repository store and a pull-request description as an
artifact: summary, criterion → evidence mapping (which test covers which criterion), validation results from the
clean environment, review and security verdicts, risks and the approvals that were given. A GitHub adapter can push
the branch and open a *draft* PR when explicitly configured; Software Engineering Agents has no merge tool and no permission to merge.

## Consequences
A human always reviews and merges. Approvals for dependency, schema and configuration changes are recorded with who
decided and why (`approvals` table, audit trail).
