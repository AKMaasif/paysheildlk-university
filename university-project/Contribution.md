# Project Contributions

## Project work

PayShield is a payment-protection system that identifies potentially risky payments and coordinates customer verification
and analyst review. The team contributed to the design of the agent workflow and to identifying and filling gaps across
the application.

The project work includes:

- Designing an agent-based workflow for telecom checks, banking activity, risk assessment, alerts, customer verification,
  payment response, reporting, and analytics.
- Implementing a rules-based payment decision process. The model may help write agent notes, but it does not decide
  whether money is held, blocked, or released.
- Building backend APIs and data models, the customer portal, and the operator console.
- Adding customer step-up verification, case handling, alerts, and safe handling of uncertain or failed checks.
- Testing backend and browser workflows, recording results, and documenting setup, operation, and known limitations.

## Member contributions

### Aasif — implementation leadership

- Led and coordinated implementation of the project.
- Guided the translation of the agent design into working application components and integrated workflows.
- Helped identify implementation gaps and prioritize work needed to make the payment-protection flow complete.

### Shaith — literature review

- Reviewed background literature relevant to the project, including SIM-swap fraud, payment protection, identity
  verification, and the use of agent-based systems.
- Summarized research findings to inform the project approach and design decisions.

### Shaheer — testing all flows

- Tested the application workflows across customer and operator journeys.
- Covered normal, failure, and fallback paths, including payment alerts, customer responses, verification, payment
  outcomes, and analyst escalation.
- Used automated backend and browser tests and recorded test results and limitations.

## Shared contribution

All three members contributed to agent design and filling gaps found during project development. This included checking
that agents had clear responsibilities, decisions remained governed by deterministic rules, failures did not
automatically release a payment, and customer and analyst workflows were represented in the application and its tests.
