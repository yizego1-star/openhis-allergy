class AgentError(Exception):
    def __init__(self, code, message, evidence=None):
        super().__init__(message)
        self.code = code
        self.evidence = evidence or {}


class Uncertain(AgentError):
    def __init__(self, evidence=None):
        super().__init__('OUTCOME_UNKNOWN', '请求结果不确定；先核对原生状态，禁止自动重试。',evidence)
