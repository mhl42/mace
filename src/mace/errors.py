class MaceError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, **details):
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details

    def result(self):
        return {"error": {"code": self.code, "message": self.message, **self.details}}
