"""Stable Application-layer error contracts shared by use cases and adapters."""


class StrategyRepositoryError(RuntimeError):
    pass


class StrategyNotFoundError(StrategyRepositoryError):
    pass


class StrategyConflictError(StrategyRepositoryError):
    pass


class SuiteRepositoryError(RuntimeError):
    pass


class SuiteApprovalError(SuiteRepositoryError):
    pass


class BacktestJobError(RuntimeError):
    pass


class BacktestJobConflict(BacktestJobError):
    pass


class BacktestRunError(RuntimeError):
    pass


class BacktestRunConflict(BacktestRunError):
    pass


class AccountError(RuntimeError):
    pass


class BuyReservationError(AccountError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class IdempotencyConflict(AccountError):
    pass


class ReviewParityError(ValueError):
    pass


class MonitorPoolError(ValueError):
    pass


class ExternalBrokerEvidenceError(ValueError):
    pass


class V1EastMoneyDealReadError(ValueError):
    pass


__all__ = [
    "StrategyRepositoryError", "StrategyNotFoundError", "StrategyConflictError",
    "SuiteRepositoryError", "SuiteApprovalError",
    "BacktestJobError", "BacktestJobConflict",
    "BacktestRunError", "BacktestRunConflict",
    "AccountError", "IdempotencyConflict", "ReviewParityError",
    "MonitorPoolError", "ExternalBrokerEvidenceError", "V1EastMoneyDealReadError",
]
