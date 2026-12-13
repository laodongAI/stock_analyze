"""Versioned strategy domain and runtime for Strategy System V2."""
from .domain.expressions import EvaluationContext, EvaluationResult, ExpressionEvaluator, TruthValue
from .domain.node_registry import NodeDefinition, NodeRegistry, NodeResult
from .domain.type_checker import ExpressionTypeChecker, ValidationReport, TypeIssue

__all__ = [
    "EvaluationContext", "EvaluationResult", "ExpressionEvaluator", "TruthValue",
    "NodeDefinition", "NodeRegistry", "NodeResult",
    "ExpressionTypeChecker", "ValidationReport", "TypeIssue",
]
