"""Antigravity Agent deep-integration bridge for ok-sp.

Provides validated config management, multi-task pipeline execution, live
status/pending inspection, and native ok-script MCP server orchestration.
"""
from src.agent_bridge.catalog import TASK_ALIASES, get_catalog, resolve_task_name
from src.agent_bridge.config_manager import (
    apply_task_config,
    get_task_config,
    inspect_pending,
    inspect_status,
    restore_configs,
    snapshot_configs,
)

__all__ = [
    'TASK_ALIASES',
    'apply_task_config',
    'get_catalog',
    'get_task_config',
    'inspect_pending',
    'inspect_status',
    'resolve_task_name',
    'restore_configs',
    'snapshot_configs',
]
