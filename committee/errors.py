class Rejected(Exception):
    """Only constant, non-sensitive descriptions may cross the wire."""

    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.status = status

    def public(self):
        return {"error": self.code, "message": str(self)}


def require(condition, code: str, message: str, status: int = 409):
    if not condition:
        raise Rejected(code, message, status)
