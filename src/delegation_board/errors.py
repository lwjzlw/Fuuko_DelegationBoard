class DelegationError(Exception):
    def __init__(self, message: str, code: str = "validation", exit_code: int = 1):
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code
