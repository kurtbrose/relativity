"""Adapter-local dispatch over shared expression nodes."""

from functools import singledispatch
from typing import Any, Callable, Generic, TypeVar

from .expr import Expr

Context = TypeVar("Context")
Node = TypeVar("Node", bound=Expr)
Result = TypeVar("Result")


class Evaluator(Generic[Context]):
    """Register the operations an adapter can evaluate.

    Handlers receive a node and the execution context. They choose which
    children to evaluate, in what order, and with which context.
    """

    def __init__(self) -> None:
        self._dispatch = singledispatch(self._default)

    def handles(
        self, node_type: type[Node]
    ) -> Callable[[Callable[[Node, Context], Result]], Callable[[Node, Context], Result]]:
        """Decorate a handler for a node type in this evaluator only."""
        return self._dispatch.register(node_type)

    def evaluate(self, value: object, context: Context) -> Any:
        return self._dispatch(value, context)

    @staticmethod
    def _default(value: object, _context: Context):
        if isinstance(value, Expr):
            raise TypeError(f"unsupported expression: {type(value).__name__}")
        return value
