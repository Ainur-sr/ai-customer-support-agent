# Project Instructions for AI Coding Assistants

These instructions apply to all AI coding assistants (including Cline) collaborating on the **AI Customer Support Agent** project.

## Communication and Language

- **User Communication**: Always communicate and report progress to the project owner in Russian.
- **Code & Documentation**: Write all source code, code comments, technical documentation, and Git commit messages in English.

## Workflow and Execution

- **Step-by-step Progress**: Strictly follow the implementation plan one small, manageable task at a time. Do not jump ahead or execute unplanned tasks.
- **Task Verification & Reporting**: After completing each task, thoroughly verify the changes and report clearly what was changed and what was verified.
- **Approval for Git Operations**: Do not create Git commits or push changes to a remote repository without explicit user approval.

## Engineering Principles

- **Simplicity & Maintainability**: Prefer simple, maintainable, modular, and testable solutions. Avoid premature optimization and unnecessary abstractions.
- **Testing**: Ensure that code is easily testable and accompanied by appropriate tests as the project evolves.

## Safety and Synthetic Data

- **Synthetic Data Only**: Always use synthetic customer, order, delivery, and payment data. Never use real personal or financial data.
- **No Real Transactions**: Never execute real payments, charges, or refunds under any circumstances.
- **Secrets Management**: Never commit credentials, API keys, access tokens, private keys, or secrets to version control. Always exclude them and use secure environment management.

## AWS Infrastructure and Cost Control

- **Serverless Architecture**: Use a serverless AWS architecture for the planned deployment.
- **AWS Free Plan**: Target AWS Free Tier / Free Plan limits and implement cost controls in the appropriate future implementation phases.
- **No Automatic Paid Plan**: Never switch to a paid AWS tier or trigger billable services automatically.
- **Approval for AWS Operations**: Do not create, modify, or deploy any AWS resources without explicit user approval. Never access AWS or run deployment commands without permission.
