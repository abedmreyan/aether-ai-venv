"""
dag.py — DAG dependency resolver for the Scheduler.
Uses networkx to represent and validate task dependency graphs,
topologically sort them, and determine which tasks are ready to run.
"""
from typing import Optional
import networkx as nx


class TaskDAG:
    def __init__(self):
        self.graph = nx.DiGraph()

    def add_task(self, task_id: str, deps: list[str] | None = None):
        """Add a task node with optional upstream dependency task IDs."""
        self.graph.add_node(task_id)
        for dep in (deps or []):
            self.graph.add_edge(dep, task_id)  # dep must complete before task_id

    def validate(self) -> list[str]:
        """Return list of cycle errors; empty list = valid DAG."""
        errors = []
        try:
            cycles = list(nx.simple_cycles(self.graph))
            for cycle in cycles:
                errors.append(f"Cycle detected: {' -> '.join(cycle)}")
        except Exception as e:
            errors.append(str(e))
        return errors

    def topological_order(self) -> list[str]:
        """Return tasks in execution order (dependencies first)."""
        return list(nx.topological_sort(self.graph))

    def ready_tasks(self, completed: set[str]) -> list[str]:
        """
        Return task IDs whose dependencies are all completed
        and which haven't themselves been completed yet.
        """
        ready = []
        for node in self.graph.nodes:
            if node in completed:
                continue
            preds = set(self.graph.predecessors(node))
            if preds.issubset(completed):
                ready.append(node)
        return ready

    def downstream(self, task_id: str) -> list[str]:
        """All tasks that depend (directly or transitively) on task_id."""
        return list(nx.descendants(self.graph, task_id))
