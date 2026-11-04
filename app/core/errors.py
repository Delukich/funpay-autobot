"""Errors that services raise for expected situations.

The API turns every ServiceError into a JSON response {"detail": message}
with its status code (see app/main.py), so endpoints do not need their own
try/except blocks for them.
"""


class ServiceError(Exception):
    status_code = 400

    def __init__(self, message: str, status_code: int | None = None):
        self.message = message
        if status_code is not None:
            self.status_code = status_code
        super().__init__(message)
