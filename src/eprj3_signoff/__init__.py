"""eprj3-signoff：嘉立创EDA专业版 .eprj3 工程签核工具。"""

__version__ = "1.0.0"


class RequestError(Exception):
    def __init__(self, code, name, message):
        super().__init__(message)
        self.code = code
        self.name = name
