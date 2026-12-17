# ADR 0002: Sandbox

## Status

Accepted.

## Context

The tool runs a pull request's code and tests, which are untrusted. Installing dependencies needs
the network, but the tests must not have it. GitHub Security Lab's guidance on
[preventing pwn requests](https://securitylab.github.com/resources/github-actions-preventing-pwn-requests/)
describes the risk of running such code with privileges. A container action cannot drop its own
network mid-step.

## Decision

Use one container (Docker or Podman) for the whole run. Installs run with the network on, then the
network is disconnected before any test runs. Token-like environment variables are removed. The
analyse action runs the CLI on the runner and all pull request code inside that container.

With no container runtime, the commands run as scrubbed subprocesses without network isolation, and
the report says `"sandbox": "none"`.

The alternative turned down is running the whole analysis as a container action, which could not
cut the network between the installs and the tests.

## Consequences

- With `none`, analysed code can reach the network, so the analyse action always uses the container.
- If the network cannot be disconnected, the sandbox refuses every later command. The cut uses
  Docker's network name, so under Podman it may fail and stop the run. Podman has not been tried.
