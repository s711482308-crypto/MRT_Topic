"""Machine-readable failures shared by HTTP and application services."""


class ServiceError(ValueError):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


class RunError(ServiceError):
    def __init__(self, code: str, status: int = 409):
        super().__init__(code, status)
