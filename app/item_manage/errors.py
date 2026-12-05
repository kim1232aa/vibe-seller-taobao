"""Stable errors safe to show without browser response bodies."""


class ItemManageError(RuntimeError):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(f'{code}: {message}')
