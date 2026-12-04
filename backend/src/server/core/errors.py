"""Machine-readable failures shared by HTTP and application services."""


class ServiceError(ValueError):
    def __init__(self, code: str, status: int = 400, detail: str | None = None):
        super().__init__(code)
        self.code = code
        self.status = status
        self.detail = detail if detail is not None else code


class RunError(ServiceError):
    def __init__(self, code: str, status: int = 409, detail: str | None = None):
        super().__init__(code, status, detail)
