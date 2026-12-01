class ToolError(Exception):
    def __init__(self, code: str, message: str, **details: object) -> None:
        super().__init__(message)
        self.payload: dict[str, object] = {"code": code, "message": message, **details}


def denied(action: str) -> ToolError:
    return ToolError(
        "NOT_ALLOWED",
        f"{action} is not allowed. Stop and explain to the operator which call you need and why.",
    )
