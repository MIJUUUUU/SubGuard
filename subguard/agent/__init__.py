"""Model-backed Deep Agent: prompts, guarded filesystem backend, approval-gated tools."""
from .builder import INTERRUPT_ON, SUBAGENTS, build_agent

__all__ = ["INTERRUPT_ON", "SUBAGENTS", "build_agent"]
