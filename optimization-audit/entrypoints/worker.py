import asyncio

import mistralai.workflows as workflows

from workflows.optimization_audit import OptimizationAuditWorkflow


def main() -> None:
    asyncio.run(workflows.run_worker([OptimizationAuditWorkflow]))


if __name__ == "__main__":
    main()
