# Objective — North Star (final product)

**Autonomous AI SRE & Incident Intelligence Platform**
Stack (final): Python, Claude, LangGraph, MCP, Neo4j, Qdrant, Apache Kafka, Temporal.io, OpenTelemetry.

- An AI platform that automatically **detects, diagnoses, and fixes** production infrastructure incidents.
  LangGraph supervisor–worker harness with Claude consuming real-time Kafka alert streams, traversing a
  Neo4j dependency graph for blast-radius analysis, and executing remediation via Temporal.io durable
  workflows with **human-in-the-loop gates** for critical operations.
- Agent autonomously resolves incidents via **8 custom MCP servers** (Kubernetes, PagerDuty, Grafana,
  GitHub, Slack, runbook store, metrics, alerting) with **Qdrant episodic memory** matching against
  historical incidents, targeting MTTR reduction and autonomous P2/P3 resolution rate, with full
  **OpenTelemetry trace coverage** across all agent decisions.

> This is the final product. We build a simpler version first (see BUILD_PLAN.md). The lean build is
> **Phase 1 of this Objective**, not a throwaway.
