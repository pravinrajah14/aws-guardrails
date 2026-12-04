"""Shared business state for purchasing agents, checked outside any one agent session.

AgentCore temporal policies only see one session's history. This package keeps budgets,
approvals and payments in a durable ledger that every agent and session shares, and
compares that design with a session-scoped baseline that uses real Dogwood decisions.
"""
